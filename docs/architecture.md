# Tessera architecture

This document describes the target architecture. Each phase fills in more of it; parts not
yet built are marked with their phase.

## 1. System overview

```mermaid
flowchart LR
  user(["Browser<br/>attendee · organiser · venue staff"])
  cf["CloudFront + S3<br/>static frontend"]
  cognito["Cognito user pool<br/>groups: attendee, organiser, venue_staff"]

  user -->|loads app| cf
  user -->|signs in, receives JWT| cognito

  subgraph services["Microservices: API Gateway HTTP API + Lambda (FastAPI)"]
    cat["Catalogue"]
    res["Reservation"]
    tix["Ticketing"]
    pay["Mock Payment"]
    notif["Notifications"]
  end

  user -->|"REST /v1 + JWT"| cat
  user -->|"REST /v1 + JWT"| res
  user -->|"REST /v1 + JWT"| tix

  catDb[("events")]
  resDb[("reservations")]
  tixDb[("tickets")]
  cat --- catDb
  res --- resDb
  tix --- tixDb

  res -->|"get capacity, once per event (REST)"| cat
  res -->|"charge / refund (REST, IAM-signed)"| pay
  res -->|IssueTicket message| q[["SQS ticket-issuance queue"]]
  q -->|consumed by| tix
  q -->|after max retries| dlq[["DLQ"]]

  bus{{"EventBridge bus"}}
  cat -.->|domain events| bus
  res -.->|domain events| bus
  tix -.->|domain events| bus
  bus -.-> notif
  bus -.->|Phase 3| fh["Kinesis Data Firehose"]
  fh -.-> lake[("S3 data lake<br/>raw zone, Parquet")]
  lake -.-> athena["Glue Catalog + Athena + dbt"]
  athena -.-> dash["Organiser dashboard"]
```

Solid lines are synchronous calls or owned storage. Dashed lines are asynchronous domain events.

### Components

| Component | AWS service | Why |
|---|---|---|
| Frontend | S3 + CloudFront | Static files served from a CDN over HTTPS; no servers to run. |
| Identity | Cognito user pool | Managed sign-up/sign-in that issues signed JWTs containing the user's groups. |
| API entry | API Gateway **HTTP API** | Cheaper and simpler than REST API; has a built-in **JWT authorizer** that rejects invalid/expired tokens before Lambda is invoked. |
| Compute | Lambda (Python 3.12) | Pay-per-request, scales to zero. FastAPI runs inside it via the **Mangum** adapter, so the same app also runs locally with `uvicorn`. |
| Operational data | DynamoDB, one table per service | Single-digit-ms key-value access, conditional writes for correctness, PITR backups, on-demand billing. |
| Work queue | SQS + dead-letter queue | Moves slow/fallible work (ticket issuance) off the request path, with automatic retries. |
| Domain events | EventBridge | Fan-out of "something happened" facts to any number of consumers without the producer knowing them. |
| Analytics (Phase 3) | Firehose → S3 → Glue → Athena → dbt | Serverless lake: pay per GB scanned, SQL over Parquet. |

## 2. Service boundaries

**Rule: no service reads another service's table.** A service's table is private
implementation detail; other services see it only through its REST API or the events it
publishes. This lets each service change its data model, deploy and scale independently.

| Service | Owns | Talks to |
|---|---|---|
| Catalogue | events, venues, capacity definitions | publishes `EventCreated` |
| Reservation | holds, reservations, per-event capacity counters, waitlist | calls Catalogue (capacity), Mock Payment; sends to SQS; publishes `HoldPlaced`, `ReservationConfirmed`, … |
| Ticketing | tickets, scan state | consumes SQS; publishes `TicketIssued`, `TicketScanned`, … |
| Mock Payment | payments + idempotency keys (test data, TTL 30 days) | called by Reservation (IAM-signed) |
| Notifications | nothing persistent (dedupe store only) | consumes EventBridge events |

Note that **capacity *definition*** (how many places an event has) belongs to Catalogue, while
**capacity *consumption*** (`held`, `confirmed` counters) belongs to Reservation. The counter
must sit in the same table as the reservations so one service can update it atomically.
Reservation creates the counter on the first reservation for an event, by fetching the
capacity from Catalogue's API once ([ADR 0003](adr/0003-capacity-counter-initialisation.md)).

## 3. Main flow (Phase 1)

```mermaid
sequenceDiagram
  autonumber
  actor A as Attendee (browser)
  participant C as Catalogue
  participant R as Reservation
  participant P as Mock Payment
  participant Q as SQS
  participant T as Ticketing
  actor S as Venue staff

  A->>C: GET /v1/events
  C-->>A: events
  A->>R: POST /v1/reservations {eventId}
  R->>R: transaction: if available > 0, available -= 1, held += 1, write hold
  alt sold out (condition fails)
    R-->>A: 409 Conflict
  else place available
    R-->>A: 201 reservation HELD
  end
  A->>R: POST /v1/reservations/{id}/confirm {paymentMethod}
  R->>R: HELD → PAYMENT_PENDING (if not expired; the place stays held)
  R->>P: POST /v1/payments (Idempotency-Key = reservationId:attempt)
  alt declined / provider error (nothing charged)
    R->>R: back to HELD with lastPaymentError (try another method until expiry)
    R-->>A: 402 / 502 with error body
  else response lost (timeout, broken body)
    R->>P: same request, same key (replays the stored result)
    R-->>A: 200 CONFIRMED, or 202 PAYMENT_PENDING (settled later by key lookup)
  else payment succeeds
    R->>R: transaction: CONFIRMED, held -= 1, confirmed += 1, delete guard
    R-->>A: 200 CONFIRMED
    R--)Q: IssueTicket {reservationId, correlationId} (6c-2: via the table's stream)
    Q->>T: deliver message (retried on failure)
    T->>T: PutItem ticket if attribute_not_exists(reservationId)
  end
  A->>T: GET /v1/tickets?reservationId=… (poll)
  T-->>A: ticket ISSUED
  S->>T: POST /v1/tickets/{id}/scan
  T->>T: conditional update ISSUED → USED
  T-->>S: 200 valid, or 409 already used
```

## 4. Correctness rules

These are the places where a distributed system goes wrong. Each one maps to a
DynamoDB **condition expression**: a rule DynamoDB checks *atomically* as part of a write. If
the rule is false, the write is rejected with `ConditionalCheckFailedException` and nothing
changes. Because the check and the write happen together on the server, two concurrent
requests cannot both pass.

| Problem | Guard | Result on violation |
|---|---|---|
| Overselling the last place | Counter update with `available > 0` (`available` = capacity − held − confirmed), in one transaction with the hold | `409 Conflict` |
| Duplicate ticket when SQS redelivers a message | `PutItem` with `attribute_not_exists(reservationId)` | treat as success (already issued) |
| Double entry at the door | `UpdateItem` with `status = ISSUED` → set `USED` | `409 Conflict` |
| Payment fails after a hold was placed | Nothing was charged: the reservation goes back to `HELD` (another method can be tried); the place returns when the hold expires or is released | `402` / `502`, hold kept |
| Charged, but the reservation can't be confirmed any more | Compensation: refund the payment (idempotent refund key) | `409 HOLD_EXPIRED`, money returned |
| Duplicate domain events | Consumers dedupe on envelope `eventId` | event ignored |

## 5. Security model

1. The browser signs in with Cognito and receives an **ID/access token (JWT)**. The token
   contains `sub` (stable user ID) and `cognito:groups`.
2. **API Gateway's JWT authorizer** checks the token's signature, issuer, audience and expiry.
   Invalid tokens get `401` without invoking Lambda.
3. **The service enforces roles and ownership.** It checks group membership (e.g. only
   `venue_staff` may scan) and that the caller owns the resource (an attendee's `sub` must
   match `reservation.userId`). A failure here returns `403`. The gateway can't do this part,
   because only the service knows who owns a record.
4. Lambdas get **least-privilege IAM roles**: each function may access only its own table,
   queue and bus.
5. **Service-to-service calls:** Reservation → Catalogue uses the public, token-less
   `GET /v1/events/{id}` (browsing is public). Reservation → Mock Payment uses an IAM-authorised route, and
   Reservation signs requests with SigV4. Only Reservation's role may invoke it
   ([ADR 0004](adr/0004-mock-payment-iam-auth.md)).

## 6. Cross-cutting conventions

- **Versioned routes:** `/v1/...`; each service publishes an `openapi.yaml`.
- **Error body:** `{"error": {"code": "...", "message": "...", "correlationId": "..."}}`.
- **Correlation ID:** `X-Correlation-Id` is generated at the edge if missing, then propagated
  via HTTP headers, SQS message attributes and event envelopes. It appears in every JSON log line.
- **Event envelope:** `{eventId, eventType, version, occurredAt, correlationId, data}`.
- **Health checks:** `GET /v1/health` on every HTTP service.
- **Resilience:** timeouts and bounded retries with backoff on every outbound HTTP call; SQS
  DLQ for poison messages; at least one CloudWatch alarm (e.g. DLQ depth > 0).
- **Privacy:** synthetic user IDs only; no names or emails in logs or the lake.

## 7. Deployment

- One **SAM** stack per service (`services/<name>/template.yaml`). SAM is a CloudFormation
  extension: you describe functions, APIs and tables in YAML, and `sam deploy` creates them.
- Shared resources (Cognito user pool, EventBridge bus) live in the shared stack
  `infra/shared/template.yaml` (`tessera-<env>-shared`). It's deployed first, and it publishes
  IDs and ARNs to SSM Parameter Store under `/tessera/<env>/...` for service stacks to read
  ([ADR 0002](adr/0002-shared-platform-stack.md)).
- Frontend is uploaded to S3 and served via CloudFront.

## 8. Architecture decisions

Decisions are recorded as ADRs in [docs/adr/](adr/):

| ADR | Decision |
|---|---|
| [0001](adr/0001-serverless-microservices-per-service-stack.md) | Serverless microservices: Lambda + HTTP API, one SAM stack and one DynamoDB table per service |
| [0002](adr/0002-shared-platform-stack.md) | Shared resources (Cognito, EventBridge bus) in `infra/shared/`; outputs published via SSM Parameter Store |
| [0003](adr/0003-capacity-counter-initialisation.md) | Reservation creates each event's capacity counter on first reservation, fetching capacity from Catalogue once |
| [0004](adr/0004-mock-payment-iam-auth.md) | Mock Payment is an internal HTTP API protected by IAM; Reservation signs requests with SigV4 |
| [0005](adr/0005-frontend-react-typescript-vite.md) | Frontend: React + TypeScript SPA (Vite, Mantine, TanStack Query, React Router); API types generated from OpenAPI |
