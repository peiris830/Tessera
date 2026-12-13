# Mock Payment service

**Owns:** `payments` table (test payments and idempotency keys; every item deleted by TTL
after 30 days).

A sandbox payment provider, so Reservation's timeouts, retries and compensation can be tested
against realistic failures without real money. It never sees card data: the payment method is
a test token. Internal only: every route uses API Gateway's IAM authorizer, so requests must
be signed with AWS SigV4 by a role allowed `execute-api:Invoke` on this API
([ADR 0004](../../docs/adr/0004-mock-payment-iam-auth.md)). Unsigned requests get `403` from API
Gateway before the Lambda runs. No CORS: browsers never call it.

## Endpoints

| Method | Route | Notes |
|---|---|---|
| GET | `/v1/health` | liveness check (signed, like everything else) |
| POST | `/v1/payments` | charge; `Idempotency-Key` header required; `201` payment or `402` decline |
| GET | `/v1/payments?idempotencyKey=…` | what happened to a charge: `404` = nothing charged, `409` = still running |
| GET | `/v1/payments/{paymentId}` | one payment |
| POST | `/v1/payments/{paymentId}/refunds` | full refund; `Idempotency-Key` required; `409 ALREADY_REFUNDED` / `PAYMENT_NOT_REFUNDABLE` |

Charge body: `{"reservationId", "amountMinor", "currency", "paymentMethod"}`. Amounts are
integers in the currency's smallest unit (`2500` GBP = 25.00, `2500` JPY = ¥2,500); currencies
`GBP`, `EUR`, `USD`, `CAD`, `AUD`, `SGD`, `JPY`, `LKR`, `ZAR`; `amountMinor` 1 to 100,000,000.
Currencies and the upper limit match Catalogue's `Price` (checked by `tests/contracts`).

## Test payment methods

| `paymentMethod` | Behaviour |
|---|---|
| `pm_success` | `201`, charged |
| `pm_declined` | `402 CARD_DECLINED` (recorded as `DECLINED`) |
| `pm_insufficient_funds` | `402 INSUFFICIENT_FUNDS` |
| `pm_slow` | charged after 3 s |
| `pm_timeout` | charged, then the response is held back 12 s, so the caller times out not knowing; the lookup shows `SUCCEEDED` |
| `pm_error` | `500 PROVIDER_ERROR`, nothing charged (a retry runs again) |
| `pm_malformed` | charged, but the `200` body is cut off (not valid JSON); a retry with the same key gets the real response |

The `FailureRate` template parameter (default `0`) also fails that share of charges and refunds
at random with `500 PROVIDER_ERROR`, for load tests.

## Idempotency

The caller picks the key (Reservation will use the reservation ID). The first request claims
it (`IN_PROGRESS`); the charge and the stored response are written together in one
transaction (`COMPLETED`). Then:

| Retry with the same key | Result |
|---|---|
| same body, first one finished | the original response again, header `Idempotent-Replayed: true`, no second charge |
| same body, first one still running | `409 PAYMENT_IN_PROGRESS` (retry shortly) |
| different body | `422 IDEMPOTENCY_KEY_REUSED` |

A claim left behind by a crashed request expires after 60 s; a retry with the same body may
then take it over (nothing was charged, since charging and completing are one transaction).

## Data model (`payments` table)

| Item | PK | SK |
|---|---|---|
| payment | `PAYMENT#<paymentId>` | `PAYMENT` |
| charge key record | `IDEMPOTENCY#<key>` | `CHARGE` |

## Run and test (PowerShell, from this folder)

```powershell
py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements-dev.txt
pytest                                         # unit tests (moto: no AWS calls)
uvicorn app.main:app --reload --port 8004 --app-dir src   # local, no signing (needs a table)
python scripts/export_openapi.py               # after changing routes or models
```

Deploy from the repo root with `.\scripts\deploy.ps1 mock-payment`. The stack writes
`/tessera/<env>/mock-payment/api-url` and `/tessera/<env>/mock-payment/api-id` to SSM.
`tests/e2e/test_mock_payment_api.py` signs its requests with your own credentials.

## Status

- [x] 6b-1: charges, lookup, refunds, test payment methods, idempotency, IAM-only API
