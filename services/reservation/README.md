# Reservation service

**Owns:** `reservations` table (capacity counters, active-hold guards, reservations).

Attendees hold a place on a published event for 10 minutes, then confirm it: Reservation
charges the event's price through Mock Payment and the place becomes theirs. (Ticket issuance
via SQS follows in 6c-2/6d.)

## Endpoints

All routes except health need a Cognito token from a user in the `attendee` group.

| Method | Route | Notes |
|---|---|---|
| GET | `/v1/health` | anyone; liveness check |
| POST | `/v1/reservations` | body `{"eventId"}`; `201 HELD` + `Location`, with the event's `price`. `409`: `SOLD_OUT`, `EVENT_STARTED`, `EVENT_NOT_BOOKABLE` (cancelled or unpriced), `ACTIVE_HOLD_EXISTS` (`Location` = the existing hold). `404 EVENT_NOT_FOUND`; `503 CATALOGUE_UNAVAILABLE` (first booking of an event only), `503 TRY_AGAIN` (too much contention) |
| GET | `/v1/reservations` | the caller's reservations, newest first; `limit`, `nextToken` |
| GET | `/v1/reservations/{id}` | owner only (`403 NOT_RESERVATION_OWNER`, `404 RESERVATION_NOT_FOUND`); settles a stale `PAYMENT_PENDING` |
| POST | `/v1/reservations/{id}/release` | owner only; gives the place back: `RELEASED` (`EXPIRED` if the hold had run out); `409 RESERVATION_NOT_HELD` if it already ended or is being paid for |
| POST | `/v1/reservations/{id}/confirm` | owner only; body `{"paymentMethod": "pm_success"}` (a Mock Payment test method, never card data). `200 CONFIRMED` (also on retry); `202 PAYMENT_PENDING` (outcome unknown: call again); `402 PAYMENT_DECLINED` / `502 PAYMENT_PROVIDER_ERROR` (nothing charged, hold kept, try again); `409`: `HOLD_EXPIRED` (a late charge is refunded), `RESERVATION_NOT_HELD`, `EVENT_NOT_BOOKABLE`, `TOO_MANY_PAYMENT_ATTEMPTS` (5). Free events confirm without payment |

Statuses: `HELD` → `PAYMENT_PENDING` → `CONFIRMED`; `HELD` → `RELEASED` or `EXPIRED`. A
declined or failed payment goes back to `HELD` with `lastPaymentError`.

Planned: `IssueTicket` to SQS on confirm (6c-2); waitlist and cancellation/refund in Phase 2.

**Calls:** Catalogue (capacity and price, once per event); Mock Payment (charge, lookup,
refund; SigV4-signed, ADR 0004). **Sends (6c-2):** `IssueTicket` to SQS. **Publishes (Phase 3):** `HoldPlaced`, `HoldExpired`, `ReservationConfirmed`,
`ReservationCancelled`, `WaitlistPromoted`.

## How "no overselling" works

The counter item stores `available` (= capacity − held − confirmed). Placing a hold is one
DynamoDB **transaction** (`TransactWriteItems`, all-or-nothing) of three writes, each with
its own condition:

1. counter: `available > 0 AND startsAt > now` → `available − 1, held + 1`
2. guard `ACTIVEHOLD#<userId>`: `attribute_not_exists` (one active hold per attendee per event)
3. reservation: `attribute_not_exists` (never overwrite)

If any condition fails, nothing is written and DynamoDB reports a reason per item, which
decides the answer (`SOLD_OUT`, `ACTIVE_HOLD_EXISTS`, ...). Two requests for the last place
can't both pass: DynamoDB checks and writes the counter as one step. `TransactionConflict`
(another transaction on the same items at that moment) is retried with jittered backoff.
Releasing is the reverse transaction, conditional on the reservation still being `HELD`, so a
place is never returned twice.

**Capacity** comes from Catalogue's public `GET /v1/events/{id}` on an event's first
reservation, when the counter is created ([ADR 0003](../../docs/adr/0003-capacity-counter-initialisation.md)).
Catalogue locks capacity once an event is published, so the copy can't go stale.

**Expiry (Phase 1, lazy):** a `HELD` reservation past `expiresAt` is shown as `EXPIRED` at once,
but its place returns only when its owner reserves that event again, releases or confirms
it. An expired hold nobody touches keeps its place until Phase 2 adds a background release.

## How confirm works

1. **Claim:** `HELD → PAYMENT_PENDING`, conditional on `status = HELD AND expiresAt > now` and
   the attempt number, stored as `paymentAttempt`. While pending, the place can't be released
   or expire, so a successful charge can always be confirmed.
2. **Charge** Mock Payment with `Idempotency-Key: <reservationId>:<attempt>` (5 s timeout).
   A lost or broken response is re-sent once with the same key: Mock Payment replays the
   stored result, so it can never charge twice.
3. **Record**, depending on the answer:
   - charged: one transaction makes the reservation `CONFIRMED`, moves the place from `held`
     to `confirmed` on the counter and deletes the guard;
   - declined or provider error: back to `HELD` with `lastPaymentError`;
   - unknown: stays `PAYMENT_PENDING` (`202`).

**Recovery:** a `PAYMENT_PENDING` older than 30 s is settled on the next confirm or GET by
looking the attempt's key up in Mock Payment: charged → `CONFIRMED`, not charged → `HELD`,
still running → left alone.

**Compensation:** if the charge succeeded but the confirm transaction's condition fails (the
reservation was returned to `HELD` by a recovery meanwhile), the payment is refunded (key
`refund:<id>:<attempt>`), noted in `refundedPaymentIds`, and the caller gets
`409 HOLD_EXPIRED`.

## Data model (`reservations` table, single-table design)

| Item | PK | SK | Attributes |
|---|---|---|---|
| Counter | `EVENT#<eventId>` | `COUNTER` | `capacity`, `available`, `held`, `confirmed`, `startsAt`, `price` |
| Active-hold guard | `EVENT#<eventId>` | `ACTIVEHOLD#<userId>` | `reservationId`, `expiresAt` |
| Reservation | `RESERVATION#<id>` | `RESERVATION` | `eventId`, `userId`, `status`, `createdAt`, `updatedAt`, `expiresAt`, `price`, `paymentAttempt`, `paymentStartedAt`, `paymentId`, `confirmedAt`, `lastPaymentError`, `correlationId`, `refundedPaymentIds` |

GSI `by-user` (`userId` + `createdAt`) lists an attendee's reservations; only reservation
items have `userId`, so the index holds nothing else. `userId` is the Cognito `sub`.

## Local development (PowerShell, from this folder)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

pytest                     # moto + fake Catalogue + controllable clock; never touches AWS
ruff check . ; ruff format --check .
python scripts/export_openapi.py            # regenerate openapi.yaml after API changes
```

## Build and deploy (AWS SAM)

Deploy after the shared stack, Catalogue and Mock Payment: this template reads their SSM parameters
(Cognito, `/tessera/<env>/catalogue/api-url`).

```powershell
sam validate --lint
$env:AWS_PROFILE = "tessera-dev"
.\scripts\deploy.ps1 reservation                 # from the repo root: sam build + sam deploy
sam delete --stack-name tessera-dev-reservation  # teardown (deletes the table and its data)
```

`HoldMinutes` (default 10) is a template parameter. End-to-end tests, including the
10-attendee race for a capacity-1 event, are in `tests/e2e/test_reservation_api.py`.

## Layout

| Path | Purpose |
|---|---|
| `src/app/main.py` | FastAPI app, middleware, OpenAPI security; `handler` is the Lambda entry point |
| `src/app/reservations.py` | `/v1/reservations` routes; maps outcomes to HTTP errors |
| `src/app/holds.py` | `HoldService`: hold rules, retry loop, lazy expiry, counter creation |
| `src/app/repository.py` | The only DynamoDB code: hold/end-hold transactions, counter, queries |
| `src/app/catalogue.py` | Catalogue client (stdlib urllib, 3 s timeout, forwards the correlation ID) |
| `src/app/models.py` | `Reservation`, `Counter`, request body, `ReservationOut`/`ReservationPage` |
| `src/app/auth.py` | `Caller` from API Gateway JWT claims; `require_attendee` (403) |
| `src/app/dependencies.py` | `get_hold_service()` (table, Catalogue URL, hold length), overridden in tests |
| `src/app/errors.py`, `correlation.py`, `logging_config.py`, `pagination.py` | Same as Catalogue (copied: each service deploys on its own) |
| `template.yaml` | SAM template: table, function, HTTP API + JWT authorizer, log groups, SSM URL |
| `openapi.yaml` | Generated API spec; a test fails if it drifts |
| `tests/` | pytest suite; `tests/cfn.py` reads `template.yaml` so moto builds the same table |
