# Tessera – Cloud-Native Event Ticketing & Data Platform

> *A tessera was the token shown to enter the theatre in ancient Rome.*
> Tessera is a distributed ticketing platform on AWS: microservices for event browsing,
> reservations and ticket validation, plus an event-driven data platform for analytics.
> Portfolio project showing software engineering and data engineering together.

## How to work with me
- I'm building this to LEARN AWS, microservices, distributed systems and data engineering.
  I'm a CS graduate with Python, SQL and Azure experience, new to AWS.
- Build step by step. Before writing a new piece, briefly explain the concept and the design
  choice (1–3 short paragraphs), then implement it. Keep changes small enough to review.
- Explain AWS-specific things (IAM policies, SAM templates, DynamoDB condition expressions,
  Firehose, Glue, Athena) the first time they appear.
- Stop and ask before anything that costs money or is hard to undo (deploying, creating
  AWS resources, deleting stacks or data). Prefer free-tier-friendly options.
- Never commit secrets, tokens, real personal data or `.env` files. Payments only through the
  mock payment service.
- Data is hybrid: test, load and analytics data is synthetic (`@example.com` users from the
  seed script). Real people may self-register, as attendees only; their email stays in
  Cognito, never in the repo, logs, events or the data lake (use the Cognito `sub` as user ID).
- Dev machine: Windows, VS Code, Python, Git, Docker. Give PowerShell-compatible commands.
- Finish one phase properly (working, tested, documented) before starting the next.
- Keep `docs/build-log.md` up to date: at the end of every step, add an entry (what was
  built, reasoning, concepts, problems hit, how it was verified) and commit it with the step.
- Explain each step to me before committing it.
- Keep this CLAUDE.md up to date: whenever a step starts, finishes, or a decision is made,
  update "Current status" / "Decisions" here. It is tracked in git and committed with the step.
- Before building a new component, present its design decisions (tech + UI) with
  alternatives and a recommendation, and get my agreement first.

## Roles
- **Attendee:** browse events, reserve, pay (mock), hold tickets, cancel, transfer, join waitlists.
  Sees only their own reservations and tickets.
- **Organiser:** create/manage only their own events and capacity; sees analytics for their events.
- **Venue staff:** scan/validate tickets at entry.
All role and ownership checks are enforced on the server.

## Services
| Service | Owns | Responsibilities |
|---|---|---|
| Catalogue | events table | Events, venues, capacity definitions, search/browse |
| Reservation | reservations table | Holds with expiry, confirmation, capacity counters, waitlist, cancellations |
| Ticketing | tickets table | Ticket issuance (async), QR codes, transfer, entry validation |
| Mock Payment | – | Sandbox payments/refunds with configurable delay, failure, malformed responses |
| Notifications | – | Consumes events, sends (logged/simulated) attendee notifications |
| Frontend | – | Attendee portal, organiser console, staff scanner page |
No service reads another service's table. Communication is via REST APIs or events only.

## Phased roadmap

### Phase 1 – Core platform (MVP)
- Browse event → reserve → pay (mock) → ticket issued async via SQS → validate at entry →
  status updated in UI.
- Cognito auth with groups `attendee`, `organiser`, `venue_staff`; 403 tests for other users'
  resources.
- No overselling (two competing requests for the last place), no double entry,
  idempotent ticket issuance, compensation when payment/reservation fails.
- Timeouts/retries, health checks, controlled failure + recovery, structured logs with
  correlation ID, one alarm, DynamoDB PITR backup/restore evidence.
- Deployed with SAM; frontend on S3 + CloudFront.

### Phase 2 – Real ticketing behaviour
- **Seat holds with expiry:** held for N minutes, auto-released (DynamoDB TTL + stream, or
  Step Functions).
- **Waitlist with auto-promotion:** cancellation/expiry promotes the next waitlisted attendee.
- **Cancellations & refunds** via mock payment (compensation flow).
- **Ticket transfer** between attendees with ownership checks.
- **QR-code tickets** + staff scanner page.

### Phase 3 – Data platform
- All domain events published to **EventBridge** (`EventCreated`, `HoldPlaced`, `HoldExpired`,
  `ReservationConfirmed`, `ReservationCancelled`, `TicketIssued`, `TicketTransferred`,
  `TicketScanned`, `WaitlistPromoted`).
- **Kinesis Data Firehose → S3 data lake** (raw zone, partitioned by date, Parquet).
- **Glue Data Catalog + Athena** for SQL over the lake.
- **dbt (dbt-athena)** models: staging → marts. Metrics: sales per event, sell-through rate,
  time-to-sell-out, hold-to-purchase conversion, no-show rate, waitlist conversion.
- Data quality tests (dbt tests / Great Expectations).
- Organiser analytics dashboard (Streamlit or Grafana).

### Phase 4 – Polish & optional extras
- CI/CD with GitHub Actions (lint, test, deploy to dev stack).
- Synthetic data generator simulating launch-day rushes (feeds load tests and the lake).
- Load tests with k6 or Locust at 3+ increasing levels.
- OpenTelemetry / X-Ray tracing.
- Optional ML: scalper/bot detection, sell-out demand forecasting.

## Stack decisions
| Concern | Choice |
|---|---|
| Language | Python 3.12, FastAPI (+ Mangum adapter for Lambda) |
| Hosting | AWS Lambda + API Gateway (HTTP API), one SAM stack per service |
| Operational data | One DynamoDB table per service |
| Identity | Amazon Cognito user pool + groups; API Gateway JWT authorizer |
| Messaging | SQS (+ DLQ) for work queues; EventBridge for domain events |
| Secrets | SSM Parameter Store / Secrets Manager |
| Frontend | React + TypeScript 5.9 + Vite SPA on S3 + CloudFront; types from OpenAPI (ADR 0005) |
| IaC | AWS SAM |
| Observability | CloudWatch Logs (JSON), metrics, alarms; X-Ray optional |
| Backup | DynamoDB point-in-time recovery |
| Data lake | Firehose → S3 (Parquet) → Glue Catalog → Athena → dbt |
| Tests | pytest, moto, httpx; k6 or Locust |

## Key correctness patterns
- **Capacity:** atomic update with `ConditionExpression: available > 0` (condition expressions
  can't do arithmetic, so the counter stores `available = capacity - held - confirmed`);
  a failed condition → `409 Conflict`.
- **Ticket issuance idempotency:** `PutItem` with `attribute_not_exists(reservationId)`.
- **Entry validation:** conditional update `status = ISSUED → USED`; a second scan → `409`.
- **Event envelope:** `{eventId, eventType, version, occurredAt, correlationId, data}`;
  consumers deduplicate on `eventId`.
- **APIs:** versioned routes (`/v1/...`), consistent error body
  `{"error": {"code", "message", "correlationId"}}`, OpenAPI spec per service.
- **Correlation ID:** `X-Correlation-Id` header, generated at the edge, propagated via HTTP
  headers, SQS message attributes and event envelopes, present in every log line.
- **No personal data in logs or the data lake:** use synthetic user IDs only.

## Repo layout (target)
```
/docs                    architecture diagrams, ADRs, test evidence
/infra/shared            shared SAM stack (Cognito, EventBridge bus), outputs via SSM (ADR 0002)
/infra/frontend          S3 + CloudFront hosting for /frontend
/services/catalogue      src/app/ (packaged; SAM CodeUri: src/), src/requirements.txt, tests/,
                         scripts/, openapi.yaml (generated), template.yaml
/services/reservation
/services/ticketing
/services/mock-payment
/services/notifications
/frontend
/data-platform           firehose/glue infra, dbt project, dashboard
/tests/e2e               end-to-end tests
/tests/load              k6/Locust scripts
/scripts                 synthetic data generator, seed, backup/restore helpers
.github/workflows        CI/CD
README.md                overview, prerequisites, config variable names, deploy/teardown, tests
```

## Decisions log (details in docs/adr and docs/build-log.md)
- Region us-east-1; AWS CLI profile `tessera-dev` (`aws login`, temporary credentials).
- Dev IAM user: PowerUserAccess + inline `tessera-deployer-iam` (manage `tessera-*` roles only).
- Budgets exist ($1 zero-spend alert, $10 monthly); don't create more (first two free).
- Frontend (ADR 0005): React + TS 5.9 + Vite, Mantine 9 (compact-ish, Stitch-derived blue
  theme), TanStack Query, React Router, Tabler icons, Plus Jakarta Sans + JetBrains Mono,
  one app with role-aware nav, split-view layout ("less whitespace" = use space for content),
  times in viewer's local time + offset, generated mosaic covers.
- Sign-in (5b): Cognito classic hosted UI + OAuth 2.0 authorization code + PKCE (option B1,
  free on Lite tier); tokens per tab (sessionStorage); access token sent to APIs.
- Browsing is public (no sign-in); writes and drafts require auth.
- 5b-2 (agreed): Cognito domain = auto prefix `tessera-<env>-<8 hex from stack ID>` (classic
  hosted UI, `ManagedLoginVersion: 1`); OAuth code flow only, scopes `openid email`,
  callback/logout URLs as template parameters; tokens unchanged (60 min / 7 days).
  Self sign-up ON (hybrid data rule): email verification by code (Cognito default sender,
  50/day), post-confirmation Lambda adds self-registered users to `attendee`; organiser and
  staff only via the seed script. Login page styled with blue CSS only (no logo, no fonts).
  Frontend config: committed `frontend/.env.example` + `scripts/frontend-env.ps1` writing
  gitignored `.env.local` from SSM.
- 5b-3 (agreed): single "Sign in" button (sign-up via Cognito's page; privacy note in a
  popover on an info icon beside it); silent token refresh, notification if it fails; full
  sign-out (revoke + Cognito /logout); organiser pages hidden from nav for non-organisers,
  direct visits show a sign-in or "Organisers only" panel; return to the original page after
  sign-in; roles for UI from the ID token's `cognito:groups` (server still enforces); user
  menu with email, role, colour-scheme toggle, sign out.
- 5c (agreed): API gets optional `to` on `GET /v1/events` (key range on the by-status-start
  index, bound into the page token like `from`); search box filters loaded events only
  (no scans, no OpenSearch); "Load more" paging; seed data = realistic synthetic events
  (`scripts/seed_events.py`: real cities, fictional venues/performers, genre templates,
  evening/weekend times, drafts (a cancelled one once a cancel endpoint exists), deterministic, `--count`, `--delete`,
  created through the real API as the two synthetic organisers). Real event APIs rejected (terms, would
  mislead visitors, synthetic-data rule).
- 5d (agreed): load all of the organiser's events automatically (100/page, cap 1,000) so
  counts/filters are exact; wait for the server on save/publish (no optimistic updates);
  after create, land on the new draft (edit + Publish); "Discard unsaved changes?" guard
  (in-app navigation + tab close); PATCH sends only changed fields; 422 under fields, 409s
  as plain-language form alert (+ Reload for EVENT_STATE_CONFLICT), correlation ID shown;
  saves refresh the organiser list and the public Browse cache.
- Unsplash photos in 5e; organiser photo upload later.
- 5e (agreed): organiser-only `GET /v1/cover-photos?query=&page=` in Catalogue proxies Unsplash
  search (key in SSM SecureString `/tessera/<env>/unsplash/access-key`, created by hand, read
  at cold start; search on Enter; 10-min cache in Lambda + browser; 503
  `COVER_SERVICE_UNAVAILABLE` when Unsplash is down/limited/unconfigured). Client sends only
  `coverPhotoId` (string, or null to remove); server looks the photo up, stores
  `cover {photoId, url, alt, color, photographerName, photographerUrl}` and sends the
  required download ping. Hotlinked from images.unsplash.com with size params; credit in
  picker + detail hero; mosaic fallback (no photo / load error). Picker = large modal grid
  (search prefilled from title, Load more); picked photo saved with Save changes/Create.
  Seed script sets covers by default from a committed per-genre photo-ID list (~2 Unsplash
  calls per published event, only when seeding; `--no-covers`; on rate limit keep mosaics +
  warn). Split: 5e-1 backend + deploy, 5e-2 frontend + seed.
- 5e-2 (agreed): `EventCover` (photo via Unsplash CDN size params, dominant colour while
  loading, mosaic if none or on error) everywhere covers show; detail hero = 21:9 banner
  (max 1,100px wide, CDN crop in the same shape) with credit pill on it (mosaic events keep the 120px strip); form starts with a preview
  banner + Choose/Remove photo; picker opens searching the title (1 call, cached), editable.
- 5f (agreed): frontend hosting in its own stack `infra/frontend` (`tessera-<env>-frontend`):
  private S3 bucket + CloudFront Origin Access Control, default `*.cloudfront.net` domain,
  CloudFront Function rewrites extensionless paths to `/index.html` (no error-page rule),
  hashed `assets/*` cached 1 year, `index.html` no-cache (no invalidations), managed
  SecurityHeadersPolicy (CSP later), PriceClass_100, no access logs. Stack writes
  `/tessera/<env>/frontend/url`; `deploy.ps1` passes localhost + that URL as Cognito
  callback/logout URLs (shared) and CORS origins (catalogue). `deploy.ps1 frontend` = stack
  deploy + `.env.local` + build + `s3 sync`. Hosted URL not shared until the "before sharing"
  items are done. Split: 5f-1 code + tests, 5f-2 deploy + browser check.
- Step 6 (agreed): 6a Reservation holds, 6b Mock Payment, 6c confirm + compensation + SQS
  `IssueTicket` (+DLQ), 6d Ticketing (consumer, idempotent issue, scan), 6e frontend flow;
  remaining Phase 1 ops items (health checks, alarm, PITR restore, correlation via SQS) = Step 7.
- 6a (agreed): one place per reservation; one active hold per user per event (guard item
  `ACTIVEHOLD#<sub>`, 409 `ACTIVE_HOLD_EXISTS` with the existing ID in `Location`); hold =
  `TransactWriteItems` (counter `available > 0` + guard + reservation), release the same way;
  `TransactionConflict` retried with jittered backoff, then 503; holds expire after
  `HOLD_MINUTES` (10): expired holds show as `EXPIRED` and are freed lazily (the owner's next
  reserve/release; confirm in 6c); background release in Phase 2. Single table PK/SK
  (`EVENT#<id>`/`COUNTER`, `EVENT#<id>`/`ACTIVEHOLD#<sub>`, `RESERVATION#<id>`/`RESERVATION`),
  GSI `by-user` (userId + createdAt); other users' reservations → 403. Routes: POST/GET
  `/v1/reservations`, GET `/v1/reservations/{id}`, POST `/v1/reservations/{id}/release`;
  `attendee` group only. Counter created from Catalogue's public `GET /v1/events/{id}` (no
  token needed now browsing is public). Race test: e2e with capacity 1 and ~10 attendees
  (10 more synthetic attendees added).
- 6b (agreed): Mock Payment owns a small on-demand table `tessera-<env>-payments` (payment
  records + idempotency items, TTL 30 days); `POST /v1/payments` (`Idempotency-Key` required;
  same key + same body replays the stored result, different body 422 `IDEMPOTENCY_KEY_REUSED`,
  still running 409 `PAYMENT_IN_PROGRESS`), lookup `GET /v1/payments?idempotencyKey=` and
  `GET /v1/payments/{id}`, full refund `POST /v1/payments/{id}/refunds` (in Phase 1: 6c needs
  it when confirm fails after a successful charge); behaviour chosen per request by test
  payment methods (`pm_success`, `pm_declined`, `pm_insufficient_funds`, `pm_slow` 3 s,
  `pm_timeout` charges then hangs 12 s, `pm_error` 500 no charge, `pm_malformed` charges then
  200 non-JSON) + `FailureRate` parameter (default 0) for load tests; tokens only, no card data.
  All routes `AWS_IAM` (ADR 0004), no CORS; stack writes `/tessera/<env>/mock-payment/api-url`
  and `api-id`; Reservation gets `execute-api:Invoke` in 6c (stdlib urllib + botocore
  SigV4Auth). Amounts in minor units. Split: 6b-1 service + deploy + e2e, 6b-2 event price
  (`price {amountMinor, currency}`) in Catalogue.
- 6b-2 (agreed): one price per event `price {amountMinor, currency}` (integer in the currency's
  smallest unit, ISO 4217 exponent: JPY has none); `amountMinor: 0` = free (6c skips payment;
  Mock Payment still requires ≥ 1); required on create, PATCH only while DRAFT (409
  `PRICE_LOCKED` once published; Reservation snapshots it with capacity on the counter, so no
  per-hold Catalogue call); organiser picks one of 9 currencies (GBP, EUR, USD, CAD, AUD, SGD,
  JPY, LKR, ZAR; Mock Payment's list matches; form remembers the last one); older items
  return `price: null` (6c refuses holds on them: `EVENT_NOT_BOOKABLE`); existing events get
  prices by a one-off backfill (`scripts/backfill_prices.py`: `--dry-run`, conditional
  `attribute_not_exists(price)`, currency from `venue.city`, unknown city → GBP, price stable
  per event ID), keeping their IDs; pricing rules shared with the seed generator. UI: amount
  in normal units + currency select + Free switch, disabled once published; "£25.00" / "Free"
  on Browse and detail in the viewer's locale; no price filter yet. Revenue is reported per
  currency in Phase 3 (no FX). Split: 6b-2a API + Mock Payment currencies + the form and
  price display (they must ship together: the new API rejects creates without a price),
  6b-2b seed prices + backfill run.
- 6c (agreed): counter snapshots `price` with capacity (null price → 409 `EVENT_NOT_BOOKABLE`;
  counters created before prices fetch it once, `attribute_not_exists(price)`); the hold copies
  the price onto the reservation (confirm charges what the attendee saw). `POST
  /v1/reservations/{id}/confirm {paymentMethod}`: HELD → `PAYMENT_PENDING` (condition `status =
  HELD AND expiresAt > now`; lazy expiry ignores it, release 409) → charge → one transaction
  CONFIRMED + counter `held-1, confirmed+1` + delete the guard. Decline keeps the hold (402
  `PAYMENT_DECLINED`, back to HELD, retry another method until expiry; max 5 attempts, 409
  `TOO_MANY_PAYMENT_ATTEMPTS`); Idempotency-Key `<reservationId>:<attempt>` (`paymentAttempt` on
  the reservation). Mock Payment via urllib + botocore SigV4Auth, 5 s timeout, Lambda 20 s:
  201 → confirm; 402 → HELD; 500 PROVIDER_ERROR → HELD + 502; timeout/malformed/connection →
  re-POST with the same key once, still unknown or 409 in progress → 202 `PAYMENT_PENDING` (call
  confirm again). Pending > 30 s is recovered on the next confirm/GET via lookup by key
  (charged → confirm, not found → HELD or EXPIRED, in progress → leave); Phase 2 sweeps the
  rest. Compensation: if the finishing transaction fails after a charge (recovery returned the
  place meanwhile) → refund (key `refund:<reservationId>:<attempt>`), 409 `HOLD_EXPIRED` (unit
  tests with injected faults). Free events confirm without payment; confirming a CONFIRMED
  reservation returns 200 unchanged. No `FAILED` status. ReservationOut adds `price`,
  `confirmedAt`, `payment {paymentId, attempts}`, `lastPaymentError {code, message}`. Role gets
  `execute-api:Invoke` on `<apiId>/*/*/v1/payments*` (api-id via an
  `AWS::SSM::Parameter::Value<String>` template parameter). `IssueTicket` via a transactional
  outbox: DynamoDB Stream on the reservations table → forwarder Lambda (event source mapping
  filter: became CONFIRMED) → SQS, envelope `{eventId, eventType: IssueTicket, version,
  occurredAt, correlationId, data {reservationId, eventId, userId}}`, correlation ID also as a
  message attribute (stored on the reservation at confirm); duplicates OK (Ticketing dedups on
  reservationId). Queue owned by the consumer: `tessera-<env>-ticketing` stack starts with only
  the `issue-ticket` queue + DLQ (5 receives, 14-day retention) + SSM `ticketing/
  issue-ticket-queue-url`/`-arn`; 6d adds the consumer; DLQ alarm in Step 7. ADR 0006 (outbox +
  queue ownership). Split: 6c-1 price snapshot + confirm + payment client + recovery + refund
  (deploy Reservation, e2e: success, decline → retry, pm_timeout 202 → confirm, pm_error, free,
  release while pending refused); 6c-2 Ticketing stack + stream + forwarder (e2e finds the
  message by reservationId).
- Synthetic users have made-up names: attendees `amara.okafor`, `liam.chen` + 10 more,
  organisers `maya.patel`, `daniel.okoro`, staff `jonas.berg` (all `@example.com`; groups in
  `scripts/synthetic_users.py` and Cognito). seed_users.py deletes the old numbered accounts.
## Current status
- [x] Phase 1 – Step 1: repo scaffold + architecture diagram (docs/architecture.md, ADR 0001)
- [x] Open architecture questions resolved as ADRs 0002–0004
- [x] Phase 1 – Step 2a–2c: Catalogue skeleton, data model + reads, auth + organiser endpoints
- [x] Phase 1 – Step 2d: Catalogue OpenAPI spec + SAM template (validated + built locally)
- [x] Phase 1 – Step 3: shared stack deployed (tessera-dev-shared, us-east-1, profile tessera-dev)
- [x] Phase 1 – Step 3b: synthetic test users (scripts/seed_users.py) + e2e token tests
- [x] Phase 1 – Step 4: Catalogue deployed (tessera-dev-catalogue) + e2e API smoke tests
- [x] Phase 1 – Step 4b: own artifacts bucket in shared stack, scripts/deploy.ps1 (deploy with
  `.\scripts\deploy.ps1 shared|catalogue|frontend`), quieter loggers, SAM-managed bucket removed
- [x] Phase 1 – Step 5: frontend (shell, sign-in, browse, organiser console, cover photos, hosting)
  - [x] 5a: Mantine shell, split view, mosaic covers, sample data (4d12144)
  - [x] 5b-1 (deployed, 20 e2e pass): public `GET /v1/events` + `GET /v1/events/{id}`
    (Authorizer NONE; PUBLISHED/CANCELLED only, drafts 404 for everyone), new
    `GET /v1/organisers/me/events/{id}` (owner reads drafts), CORS (origins param, default
    `http://localhost:5173`) + token-less `OPTIONS /v1/{proxy+}` route (app answers 204;
    without it the JWT catch-all 401s preflights), OpenAPI security per operation,
    frontend types regenerated
  - [x] 5b-2 (deployed, 25 e2e pass): shared stack (now SAM + CAPABILITY_IAM): Cognito
    domain, app client OAuth, classic hosted UI CSS, self sign-up + inline post-confirmation
    trigger `tessera-dev-post-confirmation` (→ attendee), SSM `cognito/hosted-ui-url`;
    `frontend/.env.example` + `scripts/frontend-env.ps1`; config.ts reads
    VITE_CATALOGUE_API_URL, VITE_COGNITO_AUTHORITY, VITE_COGNITO_CLIENT_ID,
    VITE_COGNITO_HOSTED_UI_URL. Privacy note only in the verification email so far.
  - [x] 5b-3 (41 Vitest tests; organiser sign-in checked by hand in the browser; self
    sign-up via the login page not yet tried by hand): `src/auth/` (session.ts interface + useSession, oidc.ts settings,
    OidcSessionProvider bridge, AuthCallbackPage, RequireOrganiser), AccountControls (Sign in
    + privacy popover / user menu), role-aware nav, `bearerToken` middleware (wired to pages
    in 5c/5d), tests use `renderAt(ui, route, organiser())` with Mantine `env="test"`
  - [x] 5c (deployed, seeded: 22 published + 3 drafts; 26 e2e + 4 generator tests, 120
    Catalogue tests, 51 Vitest tests; checked in the browser): API `to` param; Browse on the
    live API (useInfiniteQuery + Load more, server-side date range, search over loaded events,
    skeleton/empty/error with correlation ID, detail via `GET /v1/events/{id}` with list
    placeholder, "Event not found"); CatalogueProvider (one client, bearer token); tests use
    `fakeCatalogue` through the real typed client; `scripts/synthetic_events.py` +
    `seed_events.py` (no cancelled event yet: the API has no cancel endpoint)
  - [x] 5d (72 Vitest tests, no backend change; checked by hand on the hosted site in 5f-2):
    organiser console on the live API: `features/organiser/queries.ts` (load all pages,
    create/update/publish mutations refreshing my-events + Browse caches), `formMapping.ts`
    (diff-only PATCH, UTC instants, 422 message → field), EventForm (server errors, lands on
    new draft, Publish disabled while dirty), PublishDialog (form + row action),
    SaveErrorAlert (401 sign-in, conflict reload, reference), UnsavedChangesGuard
    (`useBlocker` + beforeunload; app now uses a data router: `createBrowserRouter`, tests
    `createMemoryRouter`); fakeCatalogue implements organiser routes and their 409/422 rules
  - [x] 5e: Unsplash cover photos via organiser-only backend proxy (key in SSM SecureString,
    cover URL restricted to images.unsplash.com, attribution, mosaic fallback)
    - [x] 5e-1 (deployed, key in SSM, 153 Catalogue tests, 32 e2e pass incl. real Unsplash): `app/unsplash.py` (stdlib urllib, 3 s timeout, host checks, 10-min
      search cache, download ping), `SsmKey` + `get_unsplash` in dependencies.py,
      `app/covers.py` (`GET /v1/cover-photos`, `lookup_cover`), `coverPhotoId` on
      create/PATCH (null removes; REMOVE in DynamoDB), `cover` on EventOut, template env
      `UNSPLASH_ACCESS_KEY_PARAM` + `ssm:GetParameter` on that one parameter; frontend types
      regenerated
    - [x] 5e-2 (88 Vitest tests, 6 generator tests; reseeded with photos, checked in the
      browser): `components/EventCover` (+ `CoverCredit`), `lib/unsplash.ts`,
      `organiser/CoverPicker` + `useCoverSearch` (10-min cache, no retry), form cover banner
      (`cover` form value → `coverPhotoId` diff), fake API cover routes, test setup clears
      notifications; `scripts/cover_photos.py` (4 per genre, curated with
      `scripts/find_cover_photos.py`), seed covers on published events, `--no-covers`
  - [x] 5f: host the frontend on S3 + CloudFront (https://<id>.cloudfront.net, in SSM /tessera/dev/frontend/url; not shared yet)
    - [x] 5f-1 (22 stack tests incl. the CloudFront Function run in Node, cfn-lint clean): `infra/frontend` stack, `deploy.ps1 frontend` (build + upload with
      explicit content types and cache headers), URL wired into Cognito callbacks and Catalogue CORS
    - [x] 5f-2 (deployed; headers, deep links, CORS and callbacks checked; browser check on the
      hosted URL incl. the 5d console checks): `deploy.ps1 <service> -SkipBuild` reuses the last
      build for settings-only deploys (refused if src/ or template.yaml is newer)
- [ ] Phase 1 – Step 6: reserve → pay → ticket
  - [x] 6a: Reservation service: holds with capacity counter, release, lazy expiry, race test
    - [x] 6a-1 (110 unit tests, cfn-lint clean; not deployed): `services/reservation`
      (`holds.py` retry loop + lazy expiry, `repository.py` hold/end-hold transactions,
      `catalogue.py` client), template (table + `by-user` GSI, Lambda, HTTP API, SSM
      `/tessera/<env>/reservation/api-url`), `deploy.ps1 reservation`, 10 more attendees,
      `tests/e2e/test_reservation_api.py`; counter stores `available` (no arithmetic in
      condition expressions; docs + ADR 0003 corrected)
    - [x] 6a-2 (deployed as tessera-dev-reservation; 122 unit tests, 45 e2e pass, race test
      5/5 on its own: 1 winner + 9 SOLD_OUT): Lambda concurrency quota raised 10 → 1,000
      (Service Quotas); Catalogue client retries once on 429/502/503/504/timeout;
      counter-creation `TransactionConflictException` → `ItemBusyError` → backoff + retry (was
      a 500); synthetic users reseeded, events reseeded; detail banner 21:9
  - [x] 6b: Mock Payment service (IAM auth, SigV4, test payment methods, idempotency, refunds)
    - [x] 6b-1 (deployed as tessera-dev-mock-payment; 59 unit tests, 8 e2e pass incl. unsigned
      403 and pm_timeout lookup; TTL enabled): `services/mock-payment` (`payments.py` claim →
      act → record in one transaction, `repository.py`, `routes.py`), IAM-only template,
      `deploy.ps1 mock-payment`, `tests/e2e/test_mock_payment_api.py` (httpx + botocore SigV4)
    - [x] 6b-2: event price in Catalogue
      - [x] 6b-2a (deployed: Catalogue, Mock Payment, frontend; 165 Catalogue + 59 Mock
        Payment + 101 Vitest tests, repo suite 60 incl. e2e PRICE_LOCKED): `Price`/`Currency` models, `PRICE_LOCKED`, `PRICE_REQUIRED`, Mock Payment
        currencies, `tests/contracts` (same currency list in both specs), `lib/money.ts`, form
        price fields, price on Browse/detail/organiser table, e2e bodies with prices
      - [x] 6b-2b (backfill run on dev: 25 events priced; 203 script/contract tests, repo suite
        257 incl. e2e): `scripts/pricing.py` (genre bands in pounds, city currency, fixed rates,
        box-office rounding, SHA-256 of the key → stable price) used by the seed generator and
        `scripts/backfill_prices.py`; Mock Payment's max `amountMinor` raised 10M → 100M to
        match Catalogue (an LKR summit is 18M), contract test `tests/contracts/test_prices.py`
  - [ ] 6c: confirm + compensation + `IssueTicket` SQS queue (+DLQ) (design agreed)
    - [x] 6c-1 (deployed; 198 Reservation unit tests, 9 confirm e2e, repo suite 266): price
      snapshot on counter + hold, `confirmations.py` (HELD → PAYMENT_PENDING → CONFIRMED,
      decline back to HELD, 5 attempts, 30 s recovery by key lookup, refund on a failed finish),
      `payments.py` (urllib + SigV4, same-key retry once), role `execute-api:Invoke` on
      `/v1/payments*`, Lambda timeout 20 s; `pm_timeout` confirms on the first call (same-key
      replay), the 202 path is unit-tested
    - [ ] 6c-2: Ticketing stack (queue + DLQ), reservations stream + forwarder Lambda
  - [ ] 6d: Ticketing service (SQS consumer, idempotent issuance, get tickets, scan)
  - [ ] 6e: frontend reserve → pay → ticket flow, My tickets, staff scan page
- [ ] Later (after step 4): local dev environment: docker-compose with DynamoDB Local,
  AWS_ENDPOINT_URL, table bootstrap from template.yaml, local-only auth shortcut that refuses
  to start inside Lambda; e2e smoke tests runnable against local or AWS
- [ ] Later (Phase 2/4): organiser event photo upload: S3 presigned PUT URL endpoint, imageKey
  on events, type/size validation, resize Lambda, serve via CloudFront; generated mosaic covers
  stay as fallback. List costs first (S3 ~$0.023/GB-month, CloudFront free tier).
- [ ] Later (before sharing the hosted app): "delete my account" for self-registered users,
  privacy note shown before sign-up, cleanup of never-confirmed sign-ups, bot protection
  (Cognito threat protection needs the Plus tier: list costs or use a free alternative)
- [ ] Later (user request, after the backend is stronger): visual polish pass on the frontend
  (make it more visually appealing; revisit with design options first)
- [ ] Later: IAM permissions boundary capping `tessera-*` roles the dev user creates
  (closes the inline-policy gap in the `tessera-deployer-iam` policy)
- Note: venv uses `py -3.12` (PATH python is 3.10). SAM CLI, AWS CLI, Docker installed;
  build with `sam build --use-container`.
