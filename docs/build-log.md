# Build log

How Tessera was built, step by step, and why each choice was made. New entries are added at
the end of each step.

- **Architecture** (what the system is): [architecture.md](architecture.md)
- **Decisions** (formal, one per choice): [adr/](adr/)
- **This log** (how it was built, in order): concepts, reasoning, problems hit and how
  each step was verified.

---

## Step 1: Repo scaffold and architecture

**Built:** folder layout, per-service READMEs with planned endpoints, Git hygiene files,
[architecture.md](architecture.md) (system diagram, purchase-flow sequence diagram, correctness
rules, security model) and [ADR 0001](adr/0001-serverless-microservices-per-service-stack.md).

**Why serverless (Lambda + API Gateway HTTP API) instead of containers:**
the platform is idle most of the time, with spikes at ticket launches. Lambda costs nothing
when idle and scales automatically. ECS/Fargate would bill around the clock and needs a
VPC and load balancer.

**Why one DynamoDB table per service:** "no service reads another service's table" is what
makes these real microservices, not one app split over several Lambdas. Each service can
change its data model and deploy independently. Cross-service data flows through REST, SQS
or EventBridge.

**Key idea: correctness through conditional writes.** Overselling, duplicate tickets and
double entry are each prevented by a DynamoDB *condition expression*, a rule checked
atomically as part of the write. If it fails, nothing is written, so two concurrent requests
can never both pass.

**Housekeeping choices:**
- **`.gitattributes` forces LF line endings,** because Lambda and CI run on Linux, where CRLF
  breaks scripts.
- **`.gitignore` blocks `.env` files, keys and SAM build output** from the start.

---

## Step 1b: Open questions settled as ADRs

| ADR | Decision | Reasoning |
|---|---|---|
| [0002](adr/0002-shared-platform-stack.md) | Cognito and the EventBridge bus live in a shared stack (`infra/shared/`); IDs are shared via SSM Parameter Store | CloudFormation Exports lock values while any stack imports them. SSM keeps stacks loosely coupled and is free. |
| [0003](adr/0003-capacity-counter-initialisation.md) | Reservation creates each event's capacity counter on the first booking, fetching capacity from Catalogue once | Keeps Catalogue off the purchase path. A conditional put settles the race between two "first" bookings. |
| [0004](adr/0004-mock-payment-iam-auth.md) | Mock Payment is an HTTP API with IAM auth, and Reservation signs requests with SigV4 | Stays a real HTTP dependency (timeouts and malformed responses to test), with no secrets to store and no cost. |

---

## Step 2a: Catalogue service skeleton

**Built:** a FastAPI app with `/v1/health`, correlation-ID middleware, JSON logging, a
consistent error body and a Lambda entry point. Code is in `services/catalogue/app/`.

**One app, two ways to run it.** API Gateway doesn't send Lambda an HTTP request; it sends a
JSON *event*. **Mangum** translates that event into a request FastAPI understands, and
translates the response back. So the same FastAPI app runs locally under `uvicorn` and on
Lambda via `handler = Mangum(app)`, and almost everything can be tested without AWS.

**Plumbing before endpoints**, because retrofitting it into many routes later is painful:

| Concern | How | Why |
|---|---|---|
| Correlation ID | Middleware reads `X-Correlation-Id` or generates a UUID, stores it in a `ContextVar` and echoes it in the response | Traces one user action across services. Only `[A-Za-z0-9._-]{1,128}` is accepted, to prevent log injection. |
| JSON logs | A custom formatter adds service and correlation ID; `extra={...}` adds fields | CloudWatch Logs Insights can filter on fields. The formatter replaces Lambda's own plain-text handler to avoid duplicate lines. |
| Error format | Handlers map `APIError`, HTTP errors and validation errors to `{"error": {code, message, correlationId}}` | Clients handle one shape. Crashes return a generic 500 and never a stack trace. Validation messages don't repeat what the user sent. |
| Access log | One line per request: method, path, status, duration | The path only, no query string, because query strings can carry personal data. |

**Lambda cold vs warm starts.** Module-level code (logging setup, building the app,
`Mangum(...)`) runs once, when AWS starts a new execution environment. Later "warm"
requests only call `handler`, so setup cost is paid once.

**Problems hit:**
- **Local Python was 3.10.** I installed 3.12 alongside it to match the Lambda runtime;
  the `py -3.12` launcher picks it, and each service has its own `.venv`.
- **Starlette 1.x deprecates `httpx` for its TestClient in favour of `httpx2`.** I checked
  Starlette's source before switching, because a lookalike package name is a common
  supply-chain trick.
- **Pytest now treats unexpected warnings as errors,** so library deprecations get noticed.
  One harmless Mangum warning is ignored specifically.

**Verified:** 11 tests, including one that calls `handler()` with a realistic API Gateway
event; plus a real `uvicorn` run showing JSON log lines carrying the correlation ID.

**Deliberate shortcut:** each service will keep its own copy of the plumbing until a
second service exists. Sharing code across Lambdas needs a package or Lambda layer, which
isn't worth it until we can see what's genuinely common.

---

## Step 2b: Events data model and read endpoints

**Built:** the `Event`/`EventOut` models, `EventRepository` (the only DynamoDB code),
opaque pagination tokens, `GET /v1/events` and `GET /v1/events/{eventId}`, tested with moto.

**DynamoDB modelling starts from access patterns, not normalisation.** DynamoDB only queries
efficiently by key, so you list what you need to read and design the keys for it:

| Access pattern | Served by |
|---|---|
| Get one event | Table partition key `eventId` |
| Browse upcoming published events, soonest first | GSI `by-status-start`: `status` + `startsAt` |
| An organiser's events (step 2c) | GSI `by-organiser`: `organiserId` + `startsAt` |

**Important details and the reasoning behind them:**
- **Timestamps are stored as `YYYY-MM-DDTHH:MM:SSZ` (UTC, whole seconds).** Sort keys
  compare strings character by character. One fixed format makes alphabetical order the same
  as time order; mixed offsets or fractions would quietly break sorting.
- **`create()` uses `attribute_not_exists(eventId)`.** A plain `PutItem` silently overwrites
  an existing item; the condition makes creation insert-only, atomically. It's the same
  technique Ticketing will use to issue each ticket exactly once.
- **Query, never Scan, in request paths.** A Scan reads and bills for every item in the table.
- **`get()` uses an eventually consistent read:** half the cost of a strongly consistent one.
  A sub-second lag is fine for browsing.
- **Two models for one event.** `EventOut` lists exactly the public fields (with no
  `organiserId`), so new internal fields can't leak by accident.
- **Drafts return 404, not 403,** so nobody can tell that a private event exists.
- **Datetimes without a timezone are rejected,** since `19:00` without a zone is ambiguous.

**Pagination.** DynamoDB has no "page 5"; it returns `LastEvaluatedKey` and resumes from it
when given `ExclusiveStartKey`. We give clients a base64 `nextToken` containing:
- **DynamoDB's position**, which includes `eventId` to break ties between events starting
  in the same second;
- **the original `from` time.** Without it, page 2 would recompute "now", and the saved
  position could fall outside the new range. DynamoDB rejects that, and the user would see a 500.

The token comes from the client, so it's **untrusted input**. It's checked for length, bad
base64, bad JSON and shape, then the key must be exactly one this query could have produced.
Any failure returns `400 INVALID_NEXT_TOKEN`. "Opaque" isn't the same as secret, though:
anyone can decode it, and it contains nothing sensitive.

**Testing with moto.** moto intercepts boto3 calls and serves an in-memory DynamoDB.
Every test sets fake AWS credentials, so a mistake can never reach a real account. FastAPI's
`dependency_overrides` swaps the real repository for a moto-backed one.

**Trade-offs accepted:**
- **All published events share one GSI partition.** That's fine at this scale; at large
  scale you'd split by city or month.
- **The GSIs copy every attribute** (projection `ALL`). It costs a little extra storage,
  but queries never need a second lookup.
- **Venue is stored inside each event,** rather than as a separate entity.
- **boto3 is a dev dependency only,** because the Lambda runtime already includes it. That
  keeps the deployment package small.
- **The table schema is written out in the tests for now.** The SAM template in 2c will
  define the real table, and the two must match by hand until then.

**Scope change:** creating and editing events moved to 2c, because they're organiser-only
and need the authentication work.

**Verified:** 37 tests. They include paging through 5 events 2 at a time with no gaps or
duplicates, refusing to overwrite an existing event, and rejecting tampered or reused tokens.

---

## Step 2c: Authentication, roles, ownership and organiser endpoints

**Built:** `app/auth.py` (the caller, taken from JWT claims), organiser endpoints (create,
partial update, publish, list own events), and sign-in required on every events route.
The original step 2c was split so each part stays reviewable; the OpenAPI spec and the
SAM template moved to step 2d.

**Authentication vs authorisation, and where each happens:**
1. **Cognito issues a signed JWT at sign-in.** It carries `sub` (a stable, random user ID),
   `cognito:groups` and `exp`.
2. **API Gateway's JWT authorizer verifies the token before Lambda runs:** signature, issuer,
   audience and expiry. Bad tokens get 401. Valid claims reach Lambda at
   `requestContext.authorizer.jwt.claims`, which Mangum exposes as `request.scope["aws.event"]`.
3. **The service does authorisation** (roles and ownership). It trusts the claims because only
   API Gateway can invoke the function, and it **never** reads identity from a client header.
   A test proves an `X-User-Id` header is ignored.

**AWS quirk:** HTTP API flattens list claims, so `cognito:groups` arrives as the string
`"[organiser attendee]"`. The parser accepts that form, comma-separated strings and real lists.

**The access rules:**

| Situation | Response | Reasoning |
|---|---|---|
| No identity | 401 | |
| Wrong role | 403 `FORBIDDEN` | |
| Missing, or someone else's draft | 404 | Nobody can tell a private draft exists |
| Someone else's published event | 403 `NOT_EVENT_OWNER` | It's visible anyway, so 403 reveals nothing |
| The event's state forbids the change | 409 | e.g. a cancelled event, or a second publish |

**Protecting writes against races:**
- **`UpdateItem` is an upsert:** it creates the item if it doesn't exist. Every update
  therefore includes `attribute_exists(eventId)`; otherwise a PATCH to a made-up ID would
  create a phantom event.
- **Check-then-write has a gap.** The route reads the event to give precise errors (404, 403
  or 409), but something can change before the write. So the write repeats the checks in
  its condition: `organiserId = :owner AND #status = :expected`. If the event changed
  meanwhile, the write fails with `409 EVENT_STATE_CONFLICT`. In short: the read is for
  helpful messages, and the condition is what guarantees correctness.
- **`status` is a DynamoDB reserved word,** so update expressions use `#placeholders` for
  attribute names and `:placeholders` for values. They never concatenate user input into
  an expression.

**Other choices:**
- **No mass assignment:** request models use `extra="forbid"`, so a client can't send
  `organiserId` or `status`. The server sets them.
- **Whitespace is stripped from input,** so `"   "` doesn't count as a title.
- **Capacity locks after publishing** (ADR 0003): Reservation snapshots it once bookings
  start, so changing it later would put the services out of step.
- **Events are created as DRAFT;** publishing is a separate, explicit action that requires
  a start time in the future.
- **`/v1/organisers/me/events`** uses the `by-organiser` GSI. Its page token is pinned to the
  caller, so one organiser's token can't page through another's events.
- **The pagination token's second field became a general `scope`** (the `from` time for
  browsing, the organiser ID for "my events").
- **Pydantic v2 validator reuse:** a `FutureDatetime = Annotated[AwareDatetime,
  AfterValidator(...)]` type replaced the v1-style `field_validator(...)(func)` trick.

**Testing approach:**
- **Most tests swap the caller** with `dependency_overrides` (`act_as(ORGANISER)` /
  `act_as(None)`).
- **Lambda handler tests send real API Gateway events with authorizer claims**, proving
  the whole path from claims to caller to ownership.
- **Repository tests simulate races directly:** read DRAFT, someone else publishes, then
  the draft-only edit is rejected.

**Verified:** 92 tests. They include 403 and 404 for other organisers' events, mass-assignment
attempts rejected, PATCH on a missing ID creating nothing, and the race guard holding.

---

## Step 2d: OpenAPI spec and SAM template

**Built:** `services/catalogue/template.yaml` (the infrastructure as code), a generated
`openapi.yaml` with a drift test, and tests that check the template's security and cost rules.
The code moved to a `src/` layout. Nothing is deployed yet; deploying needs the shared stack
(step 3).

**What a SAM template is:**
- **CloudFormation** is AWS's infrastructure-as-code service. You describe resources in YAML
  and CloudFormation creates, updates or deletes them as one **stack**.
- **SAM** is a shorthand on top of it. `Transform: AWS::Serverless-2016-10-31` makes types like
  `AWS::Serverless::Function` expand into the Lambda function, its IAM role and its API
  Gateway routes.
- **`sam build`** installs the dependencies into a deployment package. `sam deploy` uploads it
  and runs CloudFormation.

**What the template creates:**

| Resource | Key settings | Why |
|---|---|---|
| DynamoDB table | on-demand billing, both GSIs, PITR, deletion protection in prod only | Pay per request (≈ $0 when idle); PITR gives the backup/restore evidence Phase 1 asks for |
| Lambda function | Python 3.12, arm64, 512 MB, 10 s timeout | arm64 (Graviton) is ~20% cheaper per GB-second; 10 s fails fast instead of hanging |
| IAM policy | `GetItem`/`PutItem`/`UpdateItem` on the table, `Query` on its indexes | Least privilege: only what the code calls. No `Scan`, no `DeleteItem`, no wildcards |
| HTTP API | Cognito JWT authorizer by default; `/v1/health` public; throttling 25 req/s, burst 50 | Unauthenticated requests are rejected before Lambda runs, so they cost nothing; throttling caps runaway bills |
| Log groups | 14-day retention | Without a retention setting CloudWatch keeps logs forever and charges for storage |
| Access log format | method, path, status, latency, request ID; no IP or user identity | No personal data in logs |
| SSM parameter | `/tessera/<env>/catalogue/api-url` | Other services find this API without hard-coded URLs (ADR 0002) |

**Concepts:**
- **IAM policies** say who may do which action on which resource. SAM attaches the policy to the
  function's execution role; the function gets temporary credentials for that role automatically,
  so there are no keys in code or config.
- **SSM-typed parameters** (`AWS::SSM::Parameter::Value<String>`): the template takes a parameter
  *name* such as `/tessera/dev/cognito/issuer-url`, and CloudFormation reads its value at deploy
  time. This is how the Catalogue stack picks up the shared stack's Cognito settings.
- **The JWT authorizer** checks the token's signature against Cognito's public keys, plus issuer,
  audience and expiry. The function still enforces roles and ownership itself.
- **`!Ref`, `!GetAtt`, `!Sub`, `!If`** are CloudFormation functions: refer to a resource, read one
  of its attributes (e.g. the table ARN), build a string, choose a value by condition.

**Choices:**
- **`src/` layout:** `CodeUri: src/` packages only the app and its runtime requirements, not the
  tests, `.venv` or dev tools. boto3 is left out because the Lambda runtime already includes it.
- **The spec is generated from the code** (`scripts/export_openapi.py`) and committed. A test
  regenerates it and fails if the two differ, so the published spec can't go stale. The spec now
  documents the real error body (`ErrorResponse`) for every error code and marks which routes
  need a bearer JWT.
- **The tests read the template.** `tests/cfn.py` parses it (keeping the `!Ref`-style tags), and
  `conftest.py` builds the moto table from the template's own definition, so tests and AWS can't
  disagree about keys and indexes. `test_template.py` turns the security rules into tests: least
  privilege, only health is public, throttling set, every log group has retention, access logs
  contain no IP or identity fields.
- **`sam build --use-container`** builds inside AWS's Lambda build image. This matters because
  pydantic-core ships compiled code: a Windows build would package a Windows binary that can't
  run on Lambda. It also sidesteps local Python version issues.

**Problems hit:**
- **Cross-architecture build:** SAM warns when building arm64 on an x86 machine. Docker emulates
  ARM, so the build is slower but works. The package was checked to contain
  `_pydantic_core.cpython-312-aarch64-linux-gnu.so`, the ARM Linux binary.
- **The SAM and AWS CLIs** had to be installed (`winget install Amazon.SAM-CLI` /
  `Amazon.AWSCLI`), and Docker had to be running for the container build.

**Cost:** nothing yet; nothing is deployed. When deployed: Lambda, API Gateway and DynamoDB
on-demand cost ≈ $0 at this traffic (free tier / pay per request), PITR about $0.20 per GB-month
(well under $0.01 for this table), and the SAM artifact bucket ≈ $0.01.

**Verified:** 104 tests (spec drift, template policies, the moto table built from the template).
`sam validate --lint` passed, and `sam build --use-container` succeeded: a 9.1 MB package with
ARM binaries and no tests, venv or boto3.

---

## Step 3: AWS account setup and the shared platform stack

**Built:** `infra/shared/template.yaml`, deployed as `tessera-dev-shared` in us-east-1. It
contains the Cognito user pool, app client and the three role groups, the EventBridge bus,
and the four SSM parameters from ADR 0002. 22 policy tests, `samconfig.toml` for repeatable
deploys. This is the first step that created anything in AWS.

**Account setup (done once, not in the repo):**
- **CLI sign-in with `aws login`:** browser sign-in with the console password and MFA. The CLI
  gets temporary credentials, so there's no long-lived access key on disk. A named **profile**
  (`tessera-dev`) holds the identity and region; `$env:AWS_PROFILE` selects it per terminal.
- **Permissions:** the dev user has `PowerUserAccess`, which allows everything except IAM.
  That's enough for this stack (it has no IAM resources), but every Lambda needs an execution
  role. The admin account therefore attached an inline policy, `tessera-deployer-iam`: manage only roles named
  `tessera-*`, attach only four AWS-managed Lambda policies, and pass roles only to the
  services this project uses. Broad IAM rights would make the dev user an admin in all but
  name, since IAM can grant anything. The remaining gap (inline policies on `tessera-*` roles)
  will be closed with a permissions boundary later.
- **Budgets:** two already existed: a $1 zero-spend budget alerting at $0.01, and a $10
  monthly budget alerting at 85%, 100% and 100% forecast. The first two budgets are free and
  each extra one costs $0.02/day, so no new one was created.

**Concepts:**
- **Cognito user pool:** the user directory. At sign-in it issues an ID token (who you are),
  an access token (sent to APIs) and a refresh token. Tokens carry `sub` and `cognito:groups`
  and are signed with the pool's keys, which API Gateway checks.
- **App client and auth flows:** the client ID is the access token's `client_id`, which the JWT
  authorizers check as the audience. Only two sign-in flows are enabled. SRP lets the browser
  prove it knows the password without sending it. Admin password auth needs AWS credentials,
  so only scripts and tests can use it. Plain password sign-in is off.
- **EventBridge bus:** services publish domain events and rules route them to targets. It's
  created now so its name is fixed; publishing starts in Phase 3.
- **Change sets:** `sam deploy` shows the planned Add/Modify/Delete list and waits for
  confirmation. `Replacement: False` means a resource is updated in place and keeps its ID.
- **IaC over the console:** the template is repeatable, reviewable, tested and deleted as one
  unit. Changing managed resources by hand causes drift, so the console is for looking only.

**Choices:**
- **Lite tier, set explicitly:** new pools default to the pricier Essentials tier. Lite is
  free up to 10,000 monthly active users.
- **Admin-only user creation:** no public sign-up, so strangers can't create accounts or make
  Cognito send email. Synthetic users come from a script. To be revisited for the attendee
  portal.
- **Security settings:** email sign-in (case-insensitive), 12-character minimum password,
  optional authenticator-app MFA (SMS costs money), identical errors for "no such user" and
  "wrong password", 60-minute access tokens, revocable refresh tokens.
- **Plain CloudFormation:** there's no code to package, so no SAM transform. `sam deploy` still
  deploys it, so every stack deploys the same way.

**Problems hit:**
- **The first deploy wrote the issuer URL as `https://https://cognito-idp...`.** The template
  assumed Cognito's `ProviderURL` attribute had no scheme, but it already includes `https://`.
  Every JWT authorizer would have rejected every token, because `iss` must match exactly. The
  test had encoded the same wrong assumption, so it passed. Fixed with
  `!GetAtt UserPool.ProviderURL`, redeployed (change set: one in-place Modify), and the test
  now asserts the corrected form. Lesson: template tests check intent; only the deployed
  values prove behaviour. The next step adds a token check against the real pool.
- **VS Code's YAML extension flags `!Ref`/`!Sub` as unknown tags.** These are false alarms;
  `sam validate --lint` is the real check.

**Cost:** ≈ $0/month. Cognito Lite is free at this size, the bus is free with nothing
published, and standard SSM parameters and CloudFormation are free.

**Verified:** 22 tests and `sam validate --lint` pass. The stack shows `UPDATE_COMPLETE`. The
SSM parameters hold the right values, with a single `https://` in the issuer. The pool shows
the Lite tier, admin-only sign-up and optional MFA, and all three groups exist.

---

## Step 3b: Synthetic test users and an end-to-end token check

**Built:** `scripts/seed_users.py` and `scripts/synthetic_users.py`, which create five
synthetic users in the dev pool. Also `tests/e2e/test_cognito_tokens.py`, 10 tests that
sign those users in and verify their real tokens. Both use a root-level `.venv`
(`requirements-dev.txt`, `pyproject.toml`).

**Why:** the services trust only what API Gateway's JWT authorizer checks: signature, `iss`,
audience and expiry. Step 3 showed that template tests can encode a wrong assumption (the
`https://https://` issuer). These tests check the *deployed* pool the same way the authorizer
will, before any service depends on it.

**Users:** `attendee1`, `attendee2`, `organiser1`, `organiser2` and `staff1`, all
`@example.com` (a domain reserved for examples, so no real person is involved). Each has
exactly one group. The second attendee and organiser exist for the "someone else's
resource" 403 tests.

**Concepts:**
- **SSM SecureString:** a parameter encrypted at rest with a KMS key. The AWS-managed `aws/ssm`
  key is free. The test password is generated randomly, stored only there, and read back by
  the script and the tests. It never appears in the repo, a file, shell history or output.
  CloudFormation can't create SecureStrings, so the parameter lives outside the stack and
  `seed_users.py --delete` removes it.
- **JWKS:** a user pool publishes its public signing keys at
  `<issuer>/.well-known/jwks.json`. Verifying a token means checking its signature with
  those keys, then its claims. PyJWT does exactly what API Gateway does.
- **Access token vs ID token:** an access token has `client_id` (no `aud`), and that's what the
  authorizer checks as the audience. An ID token has `aud` equal to the client ID, plus `email`.
  APIs receive access tokens.
- **Admin-created users:** `MessageAction=SUPPRESS` sends no invitation email, and
  `admin_set_user_password(Permanent=True)` skips the forced password change.

**Choices:**
- **Idempotent seeding:** re-running repairs passwords and group membership instead of failing.
- **The script only accepts `--env dev`,** so synthetic users can't be seeded into prod.
- **One module defines the users** for both the script and the tests, so they can't disagree.
- **Named `synthetic_users.py`, not `test_users.py`,** because pytest treats `test_*.py`
  files as test modules.

**What the tests prove against the real pool:** for each user, the access token's signature
verifies, `iss` equals the SSM issuer URL exactly, `client_id` equals the app client ID and
`cognito:groups` is right. The ID token's audience is the client. Every user has a distinct
`sub`. A wrong password and an unknown user get the same `NotAuthorizedException`. The
plain-password flow is refused with `InvalidParameterException`, so the step 3 security
setting is confirmed on the live pool, not just in the template.

**Problems hit:**
- **boto3 couldn't use `aws login` credentials** (`MissingDependencyException: botocore[crt]`).
  The CLI bundles the AWS Common Runtime but the Python SDK doesn't. Fixed with
  `boto3[crt]` in `requirements-dev.txt`.

**Cost:** ≈ $0. Five monthly active users on the Lite tier (free up to 10,000), and one
standard SecureString with the AWS-managed key (KMS calls well inside the free 20,000 per
month).

**Verified:** `seed_users.py` created all 5 users (`CONFIRMED`; groups 2/2/1); 10 e2e tests
passed; the password parameter is a `SecureString`.

---

## Step 4: Catalogue deployed to AWS, with end-to-end smoke tests

**Built:** `services/catalogue/samconfig.toml` and `tests/e2e/test_catalogue_api.py`. The
Catalogue is now deployed as stack `tessera-dev-catalogue`: table, function, IAM role, HTTP
API with the JWT authorizer, log groups, and the SSM API URL. This is the first real service
running in AWS.

**Concepts:**
- **What `sam build` does:** it reads the template, chooses AWS's build image for the runtime
  and architecture (`build-python3.12:latest-arm64`), and runs pip inside it against `src/`.
  The code and Linux/ARM libraries land in `.aws-sam/build/`. Docker is needed only for this
  build: the zip must contain binaries for Lambda's OS and CPU (pydantic-core is compiled),
  which a Windows pip install wouldn't produce. GitHub Actions will take this over in Phase 4.
- **What `sam deploy` does:** it zips the build, uploads it to S3, swaps `CodeUri` for the S3
  address, then creates and runs a change set. `resolve_s3 = true` let SAM create its own
  bucket (stack `aws-sam-cli-managed-default`). Its odd name is CloudFormation auto-naming:
  stack name + logical ID + a random suffix, because bucket names are global across all accounts.
- **`CAPABILITY_IAM`:** an explicit acknowledgement that the stack creates IAM resources (the
  execution role). It's set in `samconfig.toml`.
- **Idle costs almost nothing:** Lambda, API Gateway and on-demand DynamoDB bill per request.
  Only storage (PITR, logs, the S3 artifacts) bills while idle, at fractions of a cent. There's
  nothing to "pause"; `sam delete` removes everything, and a redeploy takes about 2 minutes.

**What the smoke tests prove against the deployed API (with real Cognito tokens):**
- `/v1/health` is public. No token gets API Gateway's own 401; a forged token gets 401.
- `X-Correlation-Id` sent by the client comes back and appears in every log line.
- An attendee gets 403 `FORBIDDEN` when creating events.
- **Full lifecycle:**
  - organiser1 creates a DRAFT (201 + `Location`);
  - the attendee and organiser2 get 404 on it;
  - organiser1 publishes it, and everyone can see it;
  - organiser2 gets 403 `NOT_EVENT_OWNER` on PATCH;
  - it appears in the attendee's browse list and in organiser1's `/organisers/me/events`, not
    organiser2's.
- The test deletes its events from the table directly afterwards (dev only).

**Observed in AWS:**
- **Access log:** the 401 line has `authorizerError: "missing: token not provided"`, so it was
  rejected before Lambda ran.
- **Function logs:** one JSON line per request with `correlationId`, path only, and no IPs.
- **Latency:** a cold start of about 1.4 s (`Init Duration`) on the first request; warm
  requests about 75 ms at API Gateway.
- **The table:** PITR `ENABLED`, and empty after the tests.

**Problems hit and known limitations:**
- **API Gateway's 401 body is `{"message":"Unauthorized"}`,** not our error format. HTTP APIs
  can't customise authorizer responses (REST APIs can). Accepted, and asserted in the test so
  a change would be noticed.
- **A CloudWatch log search seemed to find nothing.** Windows PowerShell 5.1 strips embedded
  double quotes from arguments to native programs, which broke the filter pattern. The logs
  were fine. For JSON logs, use `{ $.correlationId = "..." }` patterns, or the console's Logs
  Insights.
- **Log noise:** `mangum.http` repeats each request and `botocore.credentials` logs at INFO.
  To be quietened in the next step.
- **The SAM-managed artifact bucket keeps every deploy's zip forever** (versioning, no
  lifecycle rule). It will be replaced by our own bucket in the shared stack.

**Cost:** about $0.00–0.02/month: PITR and S3 artifact storage, fractions of a cent each.
Everything else is per request and within free tiers.

**Verified:** the change set had 10 `+ Add` rows and the stack shows `CREATE_COMPLETE`. All 16
e2e tests passed on the first run (10 Cognito, 6 Catalogue). Logs, PITR and table cleanup were
checked in AWS.

---

## Step 4b: Own artifacts bucket, deploy script, quieter logs

**Built:**
- **An S3 artifacts bucket in the shared stack** (`tessera-<env>-artifacts-<account>-<region>`),
  with its bucket policy and the SSM parameter `/tessera/<env>/artifacts/bucket-name`.
- **`scripts/deploy.ps1`** (`shared` | `catalogue`).
- **Quieter third-party loggers** in the Catalogue.
- **The SAM-managed bucket stack was removed.** ADR 0002 gained an Amendments section.

**Why:**
- **The SAM-managed bucket turned on versioning with no lifecycle rule,** so every deploy's
  zip stayed forever, and it wasn't tagged as part of Tessera.
- **Our bucket is defined in IaC, tested and capped.** It lives in the shared stack because
  every service uses it and none owns it (ADR 0002).

**Concepts:**
- **Global bucket names:** S3 bucket names are unique across all AWS accounts. CloudFormation
  auto-names add a random suffix (`...-samclisourcebucket-czm8iguivi6j`); adding the account
  ID and region gives a readable name that is still unique.
- **Bucket policy (resource-based policy):** attached to the bucket, and it applies to every
  caller. Ours is a single explicit `Deny` when `aws:SecureTransport` is false. An explicit Deny
  beats any Allow in AWS's policy evaluation, so no IAM permission can override it.
- **Public access block + `BucketOwnerEnforced`:** the bucket can't be made public, whatever a
  later policy says. ACLs (the older per-object permission system) are switched off.
- **Lifecycle rule:** objects expire after 90 days. Not shorter: rolling back a failed update
  needs the *previous* deploy's zip. Unfinished multipart uploads are cleaned up after 1 day.
- **Change set details: `Static` vs `Dynamic`.** The Catalogue redeploy listed `CatalogueApi`
  as Modify. `describe-change-set` showed `Body`, `Evaluation: Dynamic`, caused by
  `CatalogueFunction.Arn`. The API definition references the function's ARN, and CloudFormation
  can't prove in advance that an updated function keeps its ARN. A code update never changes
  it, so the API was untouched. Lesson: read the details and the cause, not just the row count.

**Choices:**
- **The bucket name includes the account ID, so it stays out of committed config.**
  `samconfig.toml` no longer has `resolve_s3`, which means a plain `sam deploy` refuses to run.
  `deploy.ps1` checks the caller identity, reads the bucket from SSM, and runs `sam build` and
  `sam deploy --s3-bucket ...`, stopping at the first failure (PowerShell's
  `$ErrorActionPreference` doesn't cover exit codes from programs like `sam`, so the script
  checks `$LASTEXITCODE` itself).
- **Quieter loggers:** `mangum`, `botocore`, `boto3` and `urllib3` are set to WARNING. Mangum
  repeated our access line ("GET /v1/events 200") and botocore logged "Found credentials".

**Problems hit:**
- **Docker Desktop's engine stopped responding** (`500 Internal Server Error ... check if the
  server supports the requested API version`), although the app was open and its WSL VMs
  were running. The backend log showed the real cause: `connect tcp 192.168.65.7:2375: no
  route to host`, meaning the network link into the engine VM was broken. The "API version"
  wording was misleading. The tray "Restart" didn't restart the processes (their start time
  was unchanged). Fixed by fully restarting Docker Desktop, with `wsl --shutdown` if needed.
  The installed version (4.30, June 2024) is old, and updating it is advisable.
- **`deploy.ps1` stopped at the failed `sam build`, so nothing was half-deployed.**
- **The SAM-managed bucket was deleted before the Catalogue moved off it.** For about an hour,
  the live stack referenced a zip that no longer existed. That's harmless unless an update
  fails and needs to roll back, which is exactly why the new bucket keeps zips for 90 days.
  Order matters: redeploy onto the new bucket first, then delete the old one.

**Cost:** unchanged, ≈ $0.00–0.02/month. The old bucket's storage is gone, and the new one is
capped by its expiry rule.

**Verified:**
- **Tests and checks:** 29 shared-stack tests, 106 Catalogue tests and `sam validate --lint`
  for both templates pass.
- **Change sets:** the shared stack showed 3 `+ Add`. The Catalogue showed `CatalogueFunction`
  Modify (`Static`, new code) and `CatalogueApi` Modify (`Dynamic`, ARN reference), both
  `Replacement: False`.
- **In AWS:** the deployed function's code comes from the new bucket. All 16 e2e tests passed.
  Logs since the redeploy come only from the `catalogue` logger. The managed stack is
  `DELETE_COMPLETE`, and the new bucket is the only one in the account.

---

## Step 5a: Frontend foundation: React + TypeScript + Mantine, split-view layout

**Built:** the app in `frontend/`, ADR 0005, and `docs/design/ui-style.md`. It contains:
- **Stack:** Vite, React 19, TypeScript 5.9, Mantine 9, TanStack Query, React Router.
- **Shell:** a slim header with navigation and a light/dark toggle.
- **Pages:** browse events and My events, both built on a **split view** (list + detail pane),
  plus a create/edit form and a 404 page.
- **Mosaic covers:** generated per event.
- **A typed Catalogue client** generated from `openapi.yaml`.

The pages use clearly labelled **sample data** until sign-in (5b) and the live API (5c/5d).

**How the decisions were made:** after the first scaffold I'd chosen the libraries myself,
without discussing them; that was pointed out, and we went through each decision:
- **Mantine** over plain CSS, Tailwind or shadcn, for ready-made accessible forms, tables,
  dates and modals with theming.
- **TanStack Query** over hand-written fetching.
- **React Router** over TanStack Router: the industry standard, with typed routes as the
  trade-off.
- **One app with role-aware navigation.**

A **design study in Google Stitch** produced every screen at desktop and mobile size. Its
tokens (deep blue `#004FAD`, blue-tinted neutrals, an amber accent, 4–24px spacing) became the
Mantine theme. Its screens were corrected where they contradicted the API: no Edit on
cancelled events, capacity locked only after publishing, a cancelled state on the details
page.

"Less whitespace" first sounded like "make everything smaller". It actually meant **put empty
space to work**. Hence the split view: the selected event fills the right pane, and an idle
pane shows a summary rather than a blank box. Filters and counts sit above lists, and row
actions appear on hover.

**Concepts:**
- **Single-page app:** one HTML page plus a JS bundle. React renders each view and `fetch`es
  the APIs. `npm run build` writes static files for S3.
- **Typed client from OpenAPI:** Python models → `openapi.yaml` → TypeScript types
  (`openapi-typescript`) → `openapi-fetch` calls, so a backend change breaks the frontend
  build instead of failing in the browser. `npm run check:api` catches a forgotten
  regeneration.
- **Routing state in the URL:** `/events/:eventId` and `/organiser/events/:eventId` choose what
  the detail pane shows, so refresh, links and the back button work.
- **`VITE_*` config:** only prefixed variables reach the bundle, and everything in a bundle is
  public, so they hold IDs, never secrets.
- **Deterministic generated art:** an FNV-1a hash of the event ID seeds a small random-number
  generator (mulberry32), so the same event always gets the same mosaic and nothing is stored.
- **React purity:** components must give the same output for the same input. The linter
  rejected `Date.now()` during render, so time-dependent filtering moved into event handlers.

**Choices:**
- **Times are shown in the viewer's local time with the zone offset**
  (`12 Jul 2027, 19:30 GMT+5:30`); events have no venue time zone yet.
- **Fonts:** Plus Jakarta Sans + JetBrains Mono, **self-hosted** via `@fontsource`, so no
  request goes to Google Fonts. **Icons:** Tabler, imported per icon.
- **Covers:** generated mosaics now (free). **Unsplash photos are planned as step 5e,** after
  sign-in and the live organiser console: an organiser-only backend search proxy with the key
  in SSM, the photo saved on the event, attribution, and the mosaic as fallback. Organiser
  photo upload (S3 presigned URLs) is on the to-do list.
- **The UI mirrors server rules** (hides Edit on cancelled events, locks capacity) but never
  replaces them.

**Problems hit:**
- **`npm create vite@latest web -- --template react-ts` produced a non-React app.** Windows
  PowerShell removes a bare `--`, so npm ate `--template`. Fixed by quoting it: `'--'`.
- **`openapi-typescript` requires TypeScript 5** (`peer typescript@"^5.x"`), but create-vite
  now defaults to TypeScript 7, the native compiler without the JS API. Pinned 5.9 rather than
  forcing the install.
- **Mantine in jsdom needs stubs** for `matchMedia`, `ResizeObserver` and `document.fonts`
  (the auto-growing textarea).
- **Node's ICU formats UTC as `GMT+0`** where browsers show `GMT`; it's normalised.
- **The bundle is ~215 KB gzipped** (Mantine + dates + router + query). Code splitting is
  planned when hosting.

**Cost:** none. Everything runs locally.

**Verified:** `tsc` clean, oxlint clean (warnings fail), 17 Vitest tests pass:
- redirect and placeholder pane;
- selecting an event fills the detail pane;
- search filtering;
- no Edit on cancelled events, Publish only on drafts;
- capacity locked for published events;
- form validation messages;
- 404;
- date formatting in three zones;
- mosaic determinism;
- config validation;
- correlation IDs.

`check:api` passes and the production build succeeds.
## Phase 1 – Step 5b-1: public browsing, owner draft route, CORS

**What:** the Catalogue API is ready to be called from the browser. This is the backend part
of sign-in (5b); 5b-2 adds the Cognito login page, 5b-3 the frontend sign-in.
- `GET /v1/events` and `GET /v1/events/{eventId}` are **public**: no token. They return only
  PUBLISHED and CANCELLED events.
- Drafts are `404` on the public route for everyone, **owner included**. The owner reads them
  through the new authenticated `GET /v1/organisers/me/events/{eventId}`.
- **CORS** is configured on the HTTP API for the origins in a new `AllowedOrigins` parameter
  (default `http://localhost:5173`, the Vite dev server).
- The OpenAPI spec marks security **per operation** (`GET /v1/events` public, `POST /v1/events`
  protected), and the frontend types were regenerated.

**Why:** visitors should see what's on before signing in (decided in 5b). Keeping drafts off
the public route entirely, rather than showing them to their owner there, means that route's
answer never depends on who's asking, which keeps it simple and cacheable later. The owner's
view lives under `/organisers/me`, where a token is always required.

**Concepts:**
- **Per-route authorizers on an HTTP API:** the JWT authorizer is the default for every route;
  a route opts out with `Auth: Authorizer: NONE`. API Gateway picks the most specific route,
  so `GET /v1/events` (public) wins over `ANY /v1/{proxy+}` (JWT), while `POST /v1/events`
  still falls through to the catch-all.
- **CORS:** a browser only lets a page read a response from another origin (here: the API's
  domain vs `localhost:5173`) if the response says that origin is allowed. Before a request
  with an `Authorization` header, the browser first sends a **preflight** `OPTIONS` request
  asking "may I?". It never attaches the token to the preflight.
- **API Gateway owns CORS:** with `CorsConfiguration` set, API Gateway adds the
  `Access-Control-*` headers itself and ignores any the backend returns, so the allowed
  origins live in one place (the template).
- **Tests tie the template to the code:** a unit test checks that the template's public routes
  are exactly the app's `PUBLIC_OPERATIONS`, so they can't drift apart.

**Problems hit:**
- **Preflights were rejected with 401.** The e2e test caught it after the first deploy:
  `OPTIONS /v1/events` matched the `ANY /v1/{proxy+}` route, whose JWT authorizer rejects
  requests without a token, and preflights never carry one. Every browser call to a protected
  endpoint would have failed before being sent. Fixed with a token-less
  `OPTIONS /v1/{proxy+}` route plus a tiny middleware answering `OPTIONS` with `204`;
  API Gateway adds the CORS headers. No other method is opened.
- **API Gateway's own 401 body** is `{"message":"Unauthorized"}`, not our error format. HTTP APIs
  can't customise authorizer responses; the e2e test documents it.

**Cost:** none. Two extra routes and three Lambda permissions are free; requests are
billed as before.

**Verified:** 115 unit tests (public browse, anonymous reads, drafts 404 on the public route,
owner route incl. 403/404, OpenAPI security per operation, template-vs-code public routes,
CORS settings, preflight → 204), `sam validate --lint`, frontend typecheck and tests.
E2E against AWS: 20 tests pass, including the dev-origin preflight on a protected route (`204` with `access-control-allow-origin`), no CORS permission for an unknown origin, anonymous browsing, and drafts hidden on the public route but readable by their owner via `/organisers/me`.
## Phase 1 – Step 5b-2: Cognito login page, OAuth settings, self sign-up

**What:** the identity side of browser sign-in, in the shared stack. 5b-3 connects the app.
- **Hosted login page** at `https://tessera-dev-<8 hex>.auth.us-east-1.amazoncognito.com`:
  Cognito's classic hosted UI, styled with Tessera-blue CSS.
- **App client OAuth settings:** authorization code flow only, scopes `openid email`,
  callback `http://localhost:5173/auth/callback`, logout `http://localhost:5173/`. Both URL
  lists are template parameters.
- **Self sign-up** with an email verification code. A **post-confirmation Lambda trigger**
  adds self-registered users to `attendee`; organisers and staff are still admin-created.
- **New SSM parameter** `/tessera/dev/cognito/hosted-ui-url`.
- **Frontend config:** the committed `frontend/.env.example` names the variables;
  `scripts/frontend-env.ps1` writes the real values from SSM into the gitignored
  `.env.local`. `config.ts` now reads the issuer (OIDC "authority"), the client ID and the
  hosted UI URL; the pool ID is no longer needed.

**Decisions (agreed before building):**
- **Domain prefix from the stack ID**, not a chosen name: Cognito prefixes are unique across
  all AWS accounts, and the stack ID is unique, stable and reveals nothing about the account.
  A custom domain would need a registered domain, a hosted zone and a certificate (~$18/year).
- **Hybrid data rule.** Originally everything was synthetic. Now test, load and analytics
  data stays synthetic, but real people may sign up, **as attendees only**. Their email lives
  only in Cognito; logs, events and the data lake use Cognito's user ID. CLAUDE.md and the
  README were updated. Letting people pick "organiser" would let anyone create events.
- **Blue CSS only** on the login page: no logo (CloudFormation can't set it, so a CLI upload
  would drift), and no custom fonts (the classic UI can't load them).
- **`.env.example` + generated `.env.local`** rather than committed values: the values aren't
  secret, but they're per-deployment, go stale if a stack is recreated, and CLAUDE.md says no
  committed `.env` files.

**Concepts:**
- **OAuth 2.0 authorization code flow + PKCE:** the app sends the browser to the login page
  with a random challenge; Cognito sends it back to the callback URL with a one-time code;
  the app exchanges the code plus the secret verifier for tokens. A stolen code is useless
  without the verifier, so a public client with no secret is safe.
- **Redirect allowlist:** Cognito only redirects to the exact callback URLs listed on the
  client, so an attacker's site can't receive sign-in codes. The e2e test checks the refusal.
- **Cognito Lambda triggers:** Cognito calls a function at lifecycle points. Post-confirmation
  runs after email verification and before the first tokens, so the first token already
  carries `attendee`. The same trigger fires after a password reset, which the code ignores.
- **Avoiding a CloudFormation cycle:** the pool references the function (its trigger), so the
  function's IAM policy can't reference the pool. It allows `AdminAddUserToGroup` on this
  account's pools in this region; the code only uses the pool from Cognito's event.
- **Inline Lambda code:** the shared stack creates the artifacts bucket, so it can't upload
  code there first. The ~20 lines live in the template, and a unit test `exec`s exactly that
  code with a fake boto3.
- **The shared stack now uses the SAM Transform** and needs `CAPABILITY_IAM` for the
  trigger's role (generated by SAM, named `tessera-dev-shared-*`, so the deployer policy
  allows it).

**Problems hit:**
- **Vite refuses to import `.env*` files** (`Denied ID .env.example?raw`), a protection against
  leaking secrets into bundles. Rather than weakening it or giving app code Node types, the
  check that `.env.example` matches the expected variables moved into `frontend-env.ps1`,
  which refuses to run if they drift.
- **The change set showed `Modify IssuerUrlParameter`** although it hadn't changed: its value
  comes from `UserPool.ProviderURL`, and with the pool being modified CloudFormation can't
  know in advance that it stays the same. The token e2e tests confirmed it did.
- **The classic login page can't show custom text,** so the privacy note is in the
  verification email for now; the app's "Create account" button gets one in 5b-3.

**Cost:** none. The login page, domain, verification emails (Cognito's sender, 50/day) and the
trigger (Lambda free tier) are all free.

**Verified:** 41 shared-stack tests (OAuth settings, redirect parameters, domain, CSS uses only
Cognito's classes, trigger least privilege, and the trigger's real code: joins `attendee` on
sign-up, ignores password resets, never logs the email), `sam validate --lint`, frontend
typecheck, lint and 17 tests. E2E against AWS: 25 tests pass, including the 5 new ones:
- the pool allows sign-up and has the trigger attached;
- the client allows only the code flow;
- the login page starts sign-in for the listed callback and refuses an unlisted one
  (`redirect_mismatch`);
- invoking the deployed trigger for a temporary synthetic user (no email sent; deleted
  afterwards) puts it in `attendee`.
## Phase 1 – Step 5b-3: sign-in in the frontend

**What:** the app signs people in with Cognito's hosted login page and knows who they are.
- **Signed out:** a **Sign in** button, the colour-scheme toggle, and an ⓘ popover with the
  privacy note (new accounts are attendee accounts; the email is stored only to sign in).
  New users sign up from Cognito's page.
- **Signed in:** an avatar menu with the email, role badge(s), dark/light mode and **Sign out**.
- **Role-aware navigation:** "My events" only for organisers. Direct visits to
  `/organiser/...` show a sign-in panel (signed out) or "Organisers only" (attendee).
- **`/auth/callback`** finishes sign-in and returns the user to the page they started from.
- **`bearerToken` middleware** adds the access token to API calls; pages adopt it in 5c/5d.
- A missing `.env.local` now shows how to fix it instead of a blank page.

**Decisions (agreed before building):** single Sign in button (privacy note in a popover
beside it), silent token refresh, full sign-out, hide-and-explain for organiser pages,
return to the original page, roles for the UI from the ID token.

**Concepts:**
- **oidc-client-ts + react-oidc-context:** the library generates the PKCE verifier and
  challenge, stores the in-flight request, exchanges the code at Cognito's token endpoint and
  keeps the tokens in sessionStorage (this tab only).
- **Discovery + metadata seed:** the library reads `<issuer>/.well-known/openid-configuration`
  for Cognito's endpoints. Cognito doesn't list its revoke and logout endpoints there, so
  they're supplied (`metadataSeed` takes priority over the discovered values).
- **Silent refresh:** shortly before the 60-minute access token expires, the refresh token
  gets a new one with no redirect. A tab reopened after expiry tries once; if that fails,
  the user is signed out and told.
- **Full sign-out has three parts:** revoke the refresh token (so it can't mint new access
  tokens), forget the tab's tokens, and visit Cognito's `/logout` (ending its login cookie,
  otherwise the next "Sign in" would skip the password). Cognito's logout takes its own
  parameters (`client_id`, `logout_uri`), not the OIDC standard ones.
- **UI roles are a convenience, not security:** hiding a link doesn't stop anyone typing the
  URL, and a user could edit their token in the browser. The API verifies every token and
  enforces roles itself.
- **Open-redirect protection:** the return address travels through Cognito in `state`; only
  same-site paths are accepted (`//evil.example` and `/\evil.example` are rejected).
- **A `Session` interface of our own:** components use `useSession()`, never the library, so
  tests pass a fake session (`renderAt(ui, route, organiser())`) and the library stays in
  one file.

**Problems hit:**
- **oxlint flagged `setState` inside an effect** (the "renewing" flag): a ref now guards the
  one-off refresh instead, and the status derives from the token's own `expired` flag.
- **oxlint's fast-refresh rule** moved the non-component helpers to `auth/oidc.ts`.
- **Mantine's menu transition** left menu items hidden from Testing Library's role queries in
  jsdom. Tests now render with `MantineProvider env="test"`, which turns transitions off.
- **The bundle grew to ~245 KB gzipped** (+30 KB for the OIDC libraries); code splitting is
  still planned for hosting.

**Cost:** none. Sign-ins are Cognito Lite monthly active users (10,000 free).

**Verified:** typecheck, oxlint, 41 Vitest tests (24 new):
- the sign-in settings match the app client;
- the logout URL;
- roles from groups;
- the return-path guard against open redirects;
- signed-out, attendee and organiser headers and nav;
- the privacy note;
- the sign-out call;
- the guard panels and the loading state;
- the callback returning to the original page, ignoring a tampered address and showing
  errors;
- the bearer token present when signed in, absent when signed out.

The production build succeeds. **Manual check in the browser:** signing in as `organiser1` through
the hosted login page works and returns to the organiser console. Self sign-up through the
login page is still to be tried by hand.
## Phase 1 – Step 5c: browse events from the live API

**What:** the Browse page and event details use the deployed Catalogue API instead of sample
data, and dev has realistic events to show.
- **API:** `GET /v1/events` takes an optional `to` (inclusive). The page token now pins both
  bounds; reusing it with a different window returns 400, and `to` before `from` returns 422.
- **Browse:**
  - pages of 20 with **Load more**, then "That's everything";
  - **This week / This month** sent to the API as `to`;
  - search over the loaded events, with a "Searching N loaded events" hint;
  - skeleton rows while loading, empty and "no match" states with **Clear filters**;
  - errors with **Retry** and the correlation ID as a reference.
- **Details:** shown at once from the list's cached copy, then refreshed via
  `GET /v1/events/{id}`; a shared link loads on its own; drafts or unknown IDs show
  "Event not found".
- **`CatalogueProvider`** gives the app one client that adds the correlation ID and, when
  signed in, the access token.
- **Seed data:** `scripts/synthetic_events.py` (generator) and `scripts/seed_events.py`
  (creates events through the API as organiser1/organiser2; `--replace`, `--delete`).

**Decisions (agreed before building):**
- **Date range on the server:** filtering in the browser would be wrong with paging ("This
  week" would only look at pages already loaded).
- **Search over loaded events only:** DynamoDB can't do "contains this word" efficiently;
  a scan reads (and bills) the whole table per search, and OpenSearch costs ~$25+/month.
  The hint is honest about what's searched.
- **Realistic synthetic data, not a real event API:** real feeds (Ticketmaster etc.) restrict
  storing and redisplaying their data, real events on a mock ticketing site could mislead
  visitors, and the data rule keeps test data synthetic. Real cities, fictional venues and
  performers, genre-based titles, evening and weekend times, deterministic.

**Concepts:**
- **Key condition with BETWEEN:** a DynamoDB query may put one condition on the sort key
  (`startsAt`); `BETWEEN from AND to` makes DynamoDB read only the events in the window,
  unlike a filter, which reads first and discards afterwards (still billed).
- **Cursor paging and its token:** `LastEvaluatedKey` → opaque `nextToken`. The token carries
  the query's window, so page 2 runs the same query as page 1 even though "now" moved on.
- **TanStack Query `useInfiniteQuery`:** each page's `nextToken` is the next page's parameter;
  the cache keeps pages per filter, and retries once on server errors but not on 4xx.
- **Placeholder data:** the detail query first shows the copy already in a loaded list, so
  clicking feels instant, then replaces it with the fresh server copy.
- **Testing through the real client:** tests swap only `fetch` for an in-memory fake API that
  follows the real API's rules, so the typed client, error unwrapping and paging all run.

**Problems hit:**
- **`erasableSyntaxOnly`** (TypeScript setting from the Vite template) rejects constructor
  parameter properties; `ApiRequestError` declares its fields explicitly.
- **`useQuery` inferred the placeholder function as the data type**; an explicit
  `useQuery<Event>` fixed it.
- **The error-state test waited too briefly:** a 500 is retried once (about a second later)
  before the error shows; the test allows for that.
- **Unexpected change-set row `Modify CatalogueApi`** on a code-only deploy: the API
  references `CatalogueFunction.Arn`, so CloudFormation marks it "may change"; nothing did.
- **Garbled characters in CLAUDE.md** ("â€“" for "–") from an earlier encoding mix-up were
  repaired; no other file was affected.
- **No cancelled seed event:** the API has no cancel endpoint yet.

**Cost:** about $0: one code deploy and ~50 API calls to seed.

**Verified:**
- **Catalogue:** 120 tests, including 5 new `to` tests (window, paging inside it, token reuse
  with a different `to`, `to` before `from`, a window already over).
- **Frontend:** 51 Vitest tests, including paging, `to` sent for This week, the search hint,
  Clear filters, empty catalogue, error with reference and retry, shared link, "Event not
  found", and the token sent or not by the app's client.
- **Generator:** 4 unit tests (deterministic, valid API bodies, upcoming and spread out,
  every genre).
- **Against AWS:** 26 e2e tests, including `to`. Seeded: 22 published + 3 drafts; the public
  API shows 22, and 6 in the next 7 days.
- **Browser:** checked by hand. A visual polish pass is planned once the backend is stronger.
## Phase 1 – Step 5d: organiser console on the live API

**What:** the organiser's My events page and form use the deployed Catalogue API instead of
sample data. No backend change: every endpoint already existed and passed the e2e tests.
- **List:** loads all of the organiser's events (pages of 100, up to 1,000) so the status
  counts and filters are exact; skeleton, error with Retry, "Showing your first 1,000".
- **Create:** `POST /v1/events`, then the new draft opens in the form, ready to publish.
- **Edit:** `PATCH /v1/events/{id}` with only the changed fields; capacity locked once
  published; cancelled events are read-only.
- **Publish:** confirm dialog from the form or a table row; disabled while the form has
  unsaved changes (so what you publish is what is saved).
- **Errors:** a 422 appears under the matching field; a 409 is a plain-language alert (with
  **Reload the latest version** for `EVENT_STATE_CONFLICT`); a 401 offers sign-in; the
  correlation ID is shown as a reference.
- **"Discard unsaved changes?"** when leaving the form inside the app, and the browser's own
  prompt when closing the tab.
- A link to an event that isn't yours shows "Event not found".

**Decisions (agreed before building):**
- **Load everything** instead of paging: an organiser has tens of events, not thousands, and
  exact counts matter more than the extra requests.
- **Wait for the server** instead of optimistic updates: saves are rare and the server can
  refuse them (409/422), so showing a change before it's accepted would mislead.
- **Diff-only PATCH:** sending unchanged fields would overwrite someone else's edit made in
  another tab, and sending capacity on a published event would be refused.

**Concepts:**
- **Mutations and cache updates (TanStack Query):** after a save, the returned event replaces
  the cached copy in "my events" and the detail cache, and the public Browse queries are
  marked stale so they refetch: one source of truth, no manual reloads.
- **Data router and `useBlocker`:** React Router can only block navigation when routes run
  through a data router (`createBrowserRouter`; `createMemoryRouter` in tests). The browser
  tab close is a separate `beforeunload` event.
- **Mapping server errors to fields:** the API's 422 message names the field
  (`body.venue.city: ...`); `formMapping.fieldError` turns that into the form field's error.
- **Dates:** the form edits local time; the API receives an exact UTC instant (`...Z`).

**Problems hit:**
- **A PowerShell helper named `R` silently did nothing:** `r` is the built-in alias for
  `Invoke-History`, which wins over a function. Switched to editing files directly.
- **A test's one-off failure hit the wrong request:** `failNextWith` was set before the list
  had loaded, so the list request took it. The test now sets it after the form appears.
- **Typing a single space made no change:** the form trims text, so `' '` equals the old value
  and nothing is sent. The test types a visible character.
- **The date-time picker in jsdom:** tests click through the real picker (next month, the
  15th, submit) instead of typing a date.

**Cost:** $0 (no deploy).

**Verified:**
- **Frontend:** 72 Vitest tests (21 new): paging over 150 events, create → lands on draft
  with a UTC `startsAt`, diff-only PATCH, publish from form and row, Publish disabled while
  dirty, 422 under the field, conflict + reload, capacity locked, 401 → sign-in, the
  discard dialog, "Event not found", plus 9 `formMapping` unit tests. Typecheck, lint and
  build pass.
- **Browser:** not yet checked by hand against the live API; planned for the next browser
  session (create, publish, see it on Browse, edit, discard dialog).
## Phase 1 – Step 5e-1: Unsplash cover photos (backend)

**What:** organisers can search Unsplash through the Catalogue API and give events a cover
photo.
- `GET /v1/cover-photos?query=&page=` (organisers only): landscape, safe-search photos,
  24 per page.
- `coverPhotoId` on create and PATCH (`null` removes the cover); every event response has
  `cover` (`photoId`, `url`, `alt`, `color`, `photographerName`, `photographerUrl`) or `null`.
- `503 COVER_SERVICE_UNAVAILABLE` when Unsplash can't be used (no key, rate limited, down,
  slow); an unknown photo is a `422` on `body.coverPhotoId`.
- The access key lives in an SSM SecureString (`/tessera/dev/unsplash/access-key`), created
  by hand; the Lambda reads it on first use.

**Decisions (agreed before building):**
- **Server-side proxy:** the key never reaches the browser, and only signed-in organisers can
  spend the 50-per-hour demo allowance.
- **Client sends only the photo ID:** the server fetches the photo from Unsplash itself, so
  the stored image URL and photographer credit can't be faked. This costs one extra Unsplash
  call per saved cover.
- **SSM Parameter Store over Secrets Manager:** a standard SecureString is free, while Secrets
  Manager costs $0.40/month. Rotation isn't needed for an API key we can regenerate by hand.
- **Standard library `urllib`** instead of an HTTP package: three simple GET calls don't
  justify a bigger Lambda bundle.

**Concepts:**
- **SSM SecureString:** a parameter encrypted with KMS. `GetParameter(WithDecryption=True)`
  asks SSM to decrypt it. With the AWS-managed `aws/ssm` key, the key policy already lets the
  account's roles decrypt *through SSM*, so the role needs only `ssm:GetParameter` on that one
  parameter ARN (confirmed by the e2e test). CloudFormation can't create SecureStrings, which
  also keeps the value out of templates and the Lambda console.
- **Caching per execution environment:** the key and search results live in module memory,
  reused while a Lambda instance stays warm. A missing key isn't cached, so creating the
  parameter later works without a redeploy; a key Unsplash rejects (401) is forgotten and
  re-read.
- **Unsplash API terms:** hotlink images from `images.unsplash.com`, credit the photographer
  with referral links (`utm_source=tessera&utm_medium=referral`), and call the photo's
  `download_location` when it is actually used. The ping is sent only after the event write
  succeeds and never fails a save.
- **Validating a third party's data:** URLs from Unsplash must be https on Unsplash's own
  hosts, and colours must match `#rrggbb`; anything else is dropped or replaced, because these
  values end up in our pages.
- **Saving the Unsplash allowance:** the state checks (cancelled, capacity) run before the
  photo lookup, and re-sending the current cover makes no call.
- **DynamoDB `REMOVE`:** removing a cover deletes the attribute in the same conditional
  `UpdateItem` (`SET ... REMOVE cover`), rather than storing a null.

**Problems hit:**
- **`put-parameter` said "--value: expected one argument":** the commands were pasted in one go,
  so `Read-Host` took the next pasted line as its input and `$key` stayed empty. Unsplash keys
  can also start with `-`, which the CLI reads as an option. Running the commands line by line
  with `--value="$key"` fixed both.
- **The Lambda-handler test crashed (500)** after the change: it serves the real module-level
  app, which now needs `UNSPLASH_ACCESS_KEY_PARAM`. The test overrides the Unsplash dependency
  like it overrides the repository.
- **A PowerShell single-quoted string kept a literal `` `n ``** in an edit (escapes only work
  in double quotes); fixed by hand.

**Cost:** $0. The standard parameter and the AWS-managed KMS key are free; there is one KMS
decrypt per cold start, and Unsplash demo mode is free.

**Verified:**
- **Catalogue:** 153 tests (33 new):
  - the Unsplash client against a scripted fake: the request it sends, mapping, the 10-minute
    cache, URLs off Unsplash's hosts dropped, odd colours, 404, rate limit, 5xx, invalid JSON,
    timeouts, a missing or rejected key, ping failures;
  - `SsmKey` with moto;
  - the API: organiser-only search, validation, 503, create and PATCH with set, change,
    remove and re-send of a cover, client-supplied `cover` refused, path-changing IDs refused,
    no Unsplash call on refused updates, public reads include the cover;
  - the template: SSM access only to that one parameter, no KMS permission.
- **Against AWS:** 32 e2e/script tests, including a real Unsplash search, creating an event
  with a cover, and removing it.
- **Frontend:** types regenerated; 72 Vitest tests and typecheck still pass (the UI comes in
  5e-2).

## Phase 1 – Step 5e-2: Unsplash cover photos (frontend + seed)

**What:** cover photos show everywhere an event shows, organisers can pick one, and seeded
events have them.
- `EventCover` replaces the mosaic in Browse (64 px thumbnails), the My events table (32 px)
  and the event detail. The detail becomes a ~220 px photo banner with a
  "Photo by … on Unsplash" credit pill; events without a photo keep the 120 px mosaic strip.
- **Organiser form:** it starts with a cover preview and Choose / Change / Remove photo. The
  picker (`CoverPicker`) is a large modal grid: it opens already searching the event title,
  has Load more, and shows the selected photo's full credit. A picked photo is a normal
  unsaved change: saved with Save changes / Create, and Publish waits for it.
- **Seed:** `scripts/cover_photos.py` lists 4 curated photo IDs per genre. The seed script
  gives every published event one (drafts keep mosaics). `--no-covers` turns this off, and if
  Unsplash is unavailable it warns and carries on with mosaics.
  `scripts/find_cover_photos.py` (one search per genre) is how the list was curated.

**Why:**
- **One `EventCover` component** with the mosaic as its fallback: no photo, a URL that isn't
  on `images.unsplash.com`, and an image that fails to load all end in the same place, so no
  page can show a broken image.
- **Size-specific CDN URLs** (`w`, `h`, `fit=crop`, `auto=format`, `q=70`, at 2x for high-DPI
  screens): a 64 px thumbnail downloads a few KB instead of a full-size photo. CDN loads
  don't count against the 50-per-hour API limit.
- **Search the title on open:** one cached API call usually lands on something relevant; the
  organiser can change the words.
- **Curated seed IDs** instead of searching at seed time: a reseed costs about 2 Unsplash calls
  per published event (lookup + download ping, both done by our API), never a search, and the
  results are deterministic.

**Concepts:**
- **Image fallback in React:** `onError` on the `<img>` remembers the failed URL in state and
  renders the mosaic instead; a new URL gets a fresh try.
- **Dominant colour placeholder:** Unsplash gives each photo's average colour; it fills the
  box while the image loads, so the layout doesn't jump and the page doesn't flash white.
- **Attribution links:** the photographer link is shown only if it really points at
  `unsplash.com` (otherwise plain text), and both links carry the referral parameters
  Unsplash's terms require.
- **`useInfiniteQuery` for search:** pages of results under one cache key per query
  (lower-cased), kept 10 minutes; `retry: false` so a rate-limit 503 isn't retried into more
  rate limiting.

**Problems hit:**
- **"Found multiple elements: Changes saved":** Mantine notifications live in a global store,
  so a toast from one test was still there in the next. Earlier tests happened not to look;
  the new cover tests did. The shared test setup now clears notifications after each test.
- **The Unsplash budget:** the e2e tests, curating and a reseed all share the 50-per-hour
  allowance, so curating was one search per genre, and the seed script degrades to mosaics
  instead of failing.

**Cost:** $0 (Unsplash demo mode, images hotlinked from Unsplash's CDN).

**Verified:**
- **Frontend:** 88 Vitest tests (16 new): `EventCover` (mosaic fallback, CDN size
  parameters, colour, load error, non-Unsplash URLs refused, credit links); form mapping
  (only the photo ID is sent; on update only when changed, null to remove); the organiser
  flow through the fake API (picker searches the title, preview with credit, save, remove,
  create with a cover, the 503 message with the form still working); the detail banner.
  Typecheck, lint and build are clean.
- **Scripts:** 6 generator tests (every genre has valid photo IDs; covers vary without
  changing the generated events); ruff clean.
- **By hand:** reseeded the dev events with photos; checked Browse thumbnails, the detail
  banner and credit, and the organiser picker in the browser.

## Phase 1 – Step 5f-1: frontend hosting stack (S3 + CloudFront)

**What:** a new stack, `infra/frontend` (`tessera-dev-frontend`), to serve the React app over
HTTPS, and `.\scripts\deploy.ps1 frontend` to deploy it, build the app and upload it.
- **Private S3 bucket** for the `npm run build` output, readable only by our CloudFront
  distribution through Origin Access Control.
- **CloudFront Function** (`tessera-dev-spa-rewrite`): sends app routes without a file
  extension (`/events/<id>`, `/auth/callback`) to `/index.html`.
- **Distribution** on the default `*.cloudfront.net` domain: HTTPS only, GET/HEAD only,
  AWS-managed CachingOptimized and SecurityHeadersPolicy, `PriceClass_100`.
- **SSM:** `/tessera/dev/frontend/url` and `/tessera/dev/frontend/bucket-name`.
- **`deploy.ps1` wiring:** `shared` now passes localhost plus the hosted URL as Cognito
  callback/logout URLs, and `catalogue` passes both as CORS origins. Before the frontend
  exists, it passes localhost only, which matches the current values, so nothing changes.

**Why:**
- **Own stack:** frontend changes never touch Cognito, and the stack can be deleted on its own.
- **OAC over S3 website hosting:** website hosting needs a public bucket and has no HTTPS.
- **A function instead of an error-page rule** for deep links: CloudFront error pages apply to
  the whole distribution, so they would turn real 403/404s into `index.html` if an API is ever
  routed through it.
- **Cache headers instead of invalidations:** Vite's hashed file names make year-long caching
  safe; `index.html` is `no-cache`, so a deploy is visible immediately.
- **URL via SSM + `deploy.ps1`** rather than SSM-typed template parameters: the URL doesn't
  exist before the first frontend deploy, and the script can fall back to localhost.

**Concepts:**
- **CloudFront:** AWS's content delivery network (CDN). Edge locations cache files near
  visitors and terminate HTTPS. A *distribution* has *origins* (here, the bucket) and *cache
  behaviours* (how requests are cached and which headers are added).
- **Origin Access Control (OAC):** CloudFront signs its S3 requests with SigV4. The bucket
  policy allows the `cloudfront.amazonaws.com` service principal only when `AWS:SourceArn` is
  our distribution. Without that condition, any distribution in any account could read the
  bucket (the "confused deputy" problem).
- **CloudFront Functions:** small JavaScript handlers (`cloudfront-js-2.0` runtime) run on
  every viewer request at the edge, in under a millisecond. `AutoPublish` puts each new version
  live (it otherwise stays in the DEVELOPMENT stage).
- **Managed policies:** AWS-provided cache and response-header policies, referenced by fixed
  IDs. CachingOptimized honours each file's `Cache-Control`; SecurityHeadersPolicy adds HSTS,
  `nosniff`, `X-Frame-Options` and `Referrer-Policy`.
- **CommaDelimitedList parameters:** `CallbackUrls`/`AllowedOrigins` take `a,b`; on the CLI,
  `--parameter-overrides` replaces samconfig's list, so `Env` is passed again.

**Problems hit:**
- **MIME types on Windows:** `aws s3 sync` guesses content types from the Windows registry,
  which can label `.js` as `text/plain`, and browsers refuse module scripts served like that.
  The script uploads JS, CSS, HTML, SVG and fonts with explicit types. The font files turned
  out to live under `assets/` too, so they get the year-long cache.
- **`sam validate`: "Empty key at line 1 col 0":** the new `samconfig.toml` was written with a
  UTF-8 byte-order mark (the default for PowerShell 5.1 and my editor tool); rewritten without
  one.
- **Testing JavaScript that lives inside YAML:** the test reads `FunctionCode` from the template
  and runs it with `node -e`, so the tested code is exactly what gets deployed.

**Cost:** about $0. CloudFront's always-free tier is 1 TB and 10M requests a month, plus 2M
function invocations; the bucket holds about 1 MB; no logs and no WAF.

**Verified:**
- **Stack tests:** 22 pytest tests: the bucket is private, encrypted and refuses HTTP; only our
  distribution may read, objects only; OAC with SigV4; HTTPS redirect and GET/HEAD; managed
  policy IDs; the function association and no error-page rule; cost settings; the SSM
  contract; no IAM resources; tags. The CloudFront Function itself runs in Node for 6 app
  routes and 4 real files, and keeps the query string (the OAuth `code`).
- **Checks:** `sam validate --lint` (cfn-lint) and ruff are clean; `deploy.ps1` parses;
  `npm run build` output checked against the upload rules.
- **Not yet:** deploying. That is 5f-2.

## Phase 1 – Step 5f-2: frontend deployed + `-SkipBuild`

**What:** the frontend is live on CloudFront (`tessera-dev-frontend`), and Cognito and the
Catalogue API accept it.
- **Deploy order:** `deploy.ps1 frontend` (7 resources added, all free tier), then `shared`
  (`AppClient` modified in place: the CloudFront URL added to callback/logout URLs), then
  `catalogue` (`CatalogueApi` CORS origins). This order is only needed once: the CloudFront URL
  never changes, so later frontend deploys are just `deploy.ps1 frontend`.
- **`deploy.ps1 <service> -SkipBuild`:** deploys the previous `sam build` output instead of
  building again. It is refused when there is no build yet, when any file in `src/` or
  `template.yaml` is newer than the build, and for `shared`/`frontend`. Building stays the
  default.

**Why `-SkipBuild`:** the catalogue redeploy, a CORS-only change, also showed
`Modify CatalogueFunction`. Each container build produces slightly different bytes
(timestamps, package metadata), so CloudFormation sees a new code package even though the code
is identical. Harmless, but it hides what really changed in the change set. Reusing the build
keeps the package's fingerprint, so only the real change shows.

**Concepts:**
- **Why services need a build:** Lambda runs a zip of the code plus its libraries compiled for
  Linux on ARM (Graviton); `sam build` makes it in a Docker container that mimics Lambda.
- **Allow-lists on both sides of sign-in:** Cognito only redirects to listed callback URLs
  (stops a phishing site receiving sign-in codes); the API's CORS list tells browsers which
  sites may call it. Neither can name a CloudFront URL before it exists, hence the one-off
  redeploys.
- **CloudFront `X-Cache`:** `Miss` = fetched from S3, `Hit` = served from the edge,
  `RefreshHit` = a `no-cache` file revalidated with S3 (unchanged, so served from the edge).

**Problems hit:**
- **Unexpected `Modify CatalogueFunction`** in a settings-only change set: explained above,
  fixed with `-SkipBuild`.
- **`"$Stack:"` in a PowerShell string is a parse error** (it reads as a drive-qualified
  variable like `$env:X`); written `${Stack}:`.
- **Bundle-size warning:** `vite build` warns that the JS bundle is over 500 kB (274 kB
  gzipped). Harmless for now; code splitting is on the later list.

**Cost:** $0. The budgets showed $0.00 actual spend before the deploy, and the free-tier usage
API showed everything far below the always-free limits. Nothing in the new stack charges by
the hour.

**Verified:**
- **Live site (curl):**
  - `/` and the deep links `/events/<id>` and `/organiser/events` return 200 with
    `index.html`;
  - JS, CSS, woff2 and SVG have the right content types; `assets/*` are cached for a year
    (immutable) and `index.html`/`favicon.svg` are `no-cache`;
  - HSTS, `nosniff`, `X-Frame-Options` and `Referrer-Policy` are on every response;
  - `http://` gives a 301 to https; a missing file is a 403; the bucket opened directly is a
    403.
- **API and Cognito:**
  - CORS preflights from the CloudFront site and from localhost are allowed; another origin
    gets no allow header;
  - a GET from the site is allowed;
  - the Cognito app client lists both callback and both logout URLs.
- **By hand on the hosted site** (this also closes the 5d check): browsing with photos, the
  detail page and reloading a deep link; sign-in as organiser1 returning to the hosted site;
  create a draft with a cover, save, publish (shows on Browse); the "Discard unsaved changes?"
  dialog; sign-out.
- **`-SkipBuild`:** the script parses; refused for `frontend`; with the current build no source
  file is newer; touching `main.py` is detected (timestamp restored afterwards).

## Phase 1 – Step 6a-1: Reservation service: holds and capacity counters (code + tests)

**What:** a new service, `services/reservation`, built like Catalogue (FastAPI + Mangum on
Lambda, HTTP API with the Cognito JWT authorizer, its own DynamoDB table). Attendees can place
a hold on one place of a published event (`POST /v1/reservations`), read and list their own
holds, and release them. A hold lasts 10 minutes (`HoldMinutes` parameter). Not deployed yet:
that's 6a-2.
- **Single table, three item types:**
  - the event's capacity **counter** (`EVENT#<id>` / `COUNTER`);
  - an **active-hold guard** per attendee and event (`EVENT#<id>` / `ACTIVEHOLD#<sub>`);
  - the **reservation** (`RESERVATION#<id>` / `RESERVATION`).

  A sparse GSI `by-user` lists an attendee's reservations.
- **Placing a hold** is one `TransactWriteItems` call with three conditional writes: counter
  `available > 0 AND startsAt > now`, guard `attribute_not_exists`, reservation
  `attribute_not_exists`. **Releasing** is the reverse transaction, conditional on the
  reservation still being `HELD`.
- **Counter creation (ADR 0003):** on an event's first reservation, from Catalogue's public
  `GET /v1/events/{id}`. The client uses stdlib `urllib` with a 3 s timeout, forwards the
  correlation ID and sends no token.
- **Lazy expiry:**
  - a `HELD` hold past `expiresAt` reads as `EXPIRED` straight away;
  - its place returns when its owner reserves the same event again or releases it;
  - background release comes in Phase 2.
- `deploy.ps1 reservation` (gets the same CORS origins as Catalogue); `attendee3`–`attendee12`
  added to the synthetic users for the race test.

**Why:**
- **One transaction rather than separate writes:** if the counter were updated and the Lambda
  then crashed before writing the reservation, a place would be taken by nobody, forever. A
  transaction makes the three writes all-or-nothing.
- **The guard item** gives "one active hold per attendee per event" in the same transaction.
  That stops double-clicks and place hoarding. The 409's `Location` points at the existing
  hold, so the UI can just show it.
- **Reservations keyed by their own ID, not by user,** so another attendee's ID returns 403
  (the spec's ownership tests) instead of looking like it doesn't exist.

**Concepts:**
- **Condition expressions can't do arithmetic.** CLAUDE.md and the architecture doc said
  `held + confirmed < capacity`, but DynamoDB can only compare attributes and values. The
  counter therefore stores `available` (= capacity − held − confirmed), every write keeps it
  in step, and the rule becomes `available > 0`. The docs and ADR 0003 are corrected.
- **`TransactWriteItems`:** up to 100 writes, all or none, each with its own condition. When
  it's cancelled, `CancellationReasons` gives one code per item, in order:
  - `None`: that item was fine;
  - `ConditionalCheckFailed`: that item's condition failed;
  - `TransactionConflict`: another transaction was writing the same item at that moment.

  The code reads the reasons to decide the answer: guard failed → `ACTIVE_HOLD_EXISTS` (or
  free the expired old hold and retry); counter failed → read the counter to tell
  no-counter-yet, `EVENT_STARTED` and `SOLD_OUT` apart. Transactions cost twice a normal
  write; on-demand that's still fractions of a cent.
- **Retry with "full jitter":** `TransactionConflict` is the expected result of many people
  booking the same event at once. Each retry waits a random time up to 50 ms × 2^attempt, so
  colliding requests spread out instead of colliding again. After 6 attempts the answer is
  `503 TRY_AGAIN`.
- **A single counter item is a hot spot.** Every booking for an event writes the same item.
  That's correct and simple, but one item supports roughly 1,000 writes per second
  (transactions use two units each). Fine for Tessera; sharded counters are the known next
  step at bigger scale.
- **IAM for transactions:** there's no separate "transaction" permission. Each item is
  authorised as its own `UpdateItem`/`PutItem`/`DeleteItem`, so the policy lists those four
  plus `GetItem` and `Query` on the index.
- **Strongly consistent reads** (`ConsistentRead=True`) for the counter after a failed
  condition and for reservations by ID. GSI queries can't be strongly consistent, so a new
  hold can take about a second to show up in the list.

**Problems hit:**
- **The arithmetic condition** above: caught while designing the transaction, before any code.
- **One test assumed a single failure reason:** ending an already-ended hold fails on the
  reservation's condition *and* on the counter's (`held > 0` when held is 0). DynamoDB reports
  every failing item, so the test now checks only the reservation reason.

**Verified (local, no AWS):**
- **110 unit tests**, using moto, a fake Catalogue and a clock the tests can move forward:
  - every transaction is all-or-nothing, with the right reason per item;
  - capacity 1 gives the last place exactly once;
  - Catalogue is called once per event, and bookings keep working when it's down after
    the first;
  - expiry is inclusive at `expiresAt`, and an expired hold is freed when its owner reserves
    again;
  - a place is never returned twice; a newer hold's guard survives ending an old hold;
  - conflicts are retried with growing jittered waits, then `503`;
  - 403/404/401 rules and paging (including another attendee's token);
  - template policy tests (exact IAM actions, public routes, CORS, PITR, log retention);
  - the OpenAPI spec drift test.
- `sam validate --lint` clean; ruff clean; `deploy.ps1` parses.
- **Not yet run:** the e2e tests (`tests/e2e/test_reservation_api.py`: the 10-attendee race
  for a capacity-1 event on real DynamoDB, ownership 403, release then re-book,
  `ACTIVE_HOLD_EXISTS`). They need the new users seeded and the stack deployed (6a-2).

## Phase 1 – Step 6a-2: Reservation deployed, race test on real DynamoDB

**What:** deployed `tessera-dev-reservation` (table, Lambda, HTTP API, log groups, SSM URL),
reseeded the synthetic users and events, and ran the e2e tests against the live APIs. The race
test found two real problems, both fixed and redeployed.

**Problem 1: the account could run only 10 Lambdas at once.**
- In the first race run, 10 racers started 10 Reservation Lambdas, and Catalogue's Lambda
  (the capacity lookup on an event's first booking) had no slot left. API Gateway's access log:
  `"status":"503", "integrationError":"The Lambda function is being throttled."`
- New AWS accounts often get a concurrency quota of 10 instead of the default 1,000. Raised it
  with Service Quotas (`aws service-quotas request-service-quota-increase --service-code lambda
  --quota-code L-B99A9384 --desired-value 1000`): free, approved by email within a day.
- **Concept, quotas:** every AWS limit has a service code + quota code; some are adjustable on
  request. Worth checking before load tests.
- The Catalogue client now also retries once (after a random 0.2–0.5 s) on 429/502/503/504,
  connection errors and timeouts. Worst case 3 + 0.5 + 3 s, inside the Lambda's 10 s. 404 and
  500 are definite answers and aren't retried.

**Problem 2: a 500 when racers create the counter together.**
- Run on its own (so all 10 racers are an event's first bookings), the test gave 3 × 500.
  The traceback: `TransactionConflictException ... when calling the PutItem operation:
  Transaction is ongoing for the item`.
- Several racers found no counter and tried to create it. One created it and started its hold
  transaction on it; the others' plain `PutItem` was rejected because **a non-transactional
  write to an item that a transaction is using fails with a conflict**, not with the
  `ConditionalCheckFailed` the code expected.
- Fix: `create_counter` raises `ItemBusyError` for that error; the hold loop backs off and
  retries like any other conflict, and the retry then gets the place or `SOLD_OUT`.
- moto doesn't model in-flight transactions, so this only showed up on real DynamoDB: the
  reason the race runs as an e2e test.
- Overselling never happened, even in the failing runs: exactly one 201 every time.

**Also in this step:**
- Synthetic users have made-up names (attendees `amara.okafor`, `liam.chen` + 10 more,
  organisers `maya.patel`, `daniel.okoro`, staff `jonas.berg`); the e2e tests import them from
  `scripts/synthetic_users.py`. Events were deleted (`seed_events.py --delete`) before the old
  organiser accounts, since events are owned by the organiser's Cognito `sub`, then reseeded.
- Event detail banner: a fixed 220px height on a wide pane cropped photos to a sliver (and
  stretched a 900px image). Now a 21:9 box, max 1,100px wide, and the CDN crop is requested in
  the same shape, so the photo is cropped once and stays sharp.

**Verified:**
- 122 Reservation unit tests (new: Catalogue retry cases, counter-creation race → place or
  `SOLD_OUT`, `ItemBusyError` mapping); 89 Vitest tests; ruff, tsc, oxlint clean.
- e2e: 45/45. The race test alone 5/5: 1 winner and 9 `SOLD_OUT` each time; 0 unhandled errors
  and 0 Catalogue failures in the Lambda logs.

## Phase 1 – Step 6b-1: Mock Payment service

**What:** `services/mock-payment`, a sandbox payment provider that only signed AWS callers can
reach, deployed as `tessera-dev-mock-payment`. It exists so Reservation's confirm step (6c)
can be tested against realistic failures: declines, slow and lost responses, provider errors
and broken bodies.

**Design (agreed before building):**
- Behaviour is chosen **per request** by a test payment method (`pm_success`, `pm_declined`,
  `pm_insufficient_funds`, `pm_slow`, `pm_timeout`, `pm_error`, `pm_malformed`), like a real
  provider's test cards. That makes tests deterministic, with no redeploys. A `FailureRate`
  parameter (default 0) adds random failures for later load tests. No card data exists anywhere.
- **Idempotency keys:** the caller sends `Idempotency-Key`. The first request claims it with a
  conditional put; the payment and the response are then written in one transaction. A retry
  gets the stored response (`Idempotent-Replayed: true`); the same key with another body →
  `422 IDEMPOTENCY_KEY_REUSED`; while the first still runs → `409 PAYMENT_IN_PROGRESS`.
  A claim left by a crashed request can be taken over after 60 s.
- **Lookup** by key (`GET /v1/payments?idempotencyKey=`): the answer to "my request timed out:
  was I charged?". **Refunds** are in Phase 1 because 6c needs them when confirm fails after a
  successful charge.
- So the service owns a small table after all; the architecture doc and ADR 0004 were updated.

**Concepts:**
- **IAM authorizer + SigV4:** the caller signs the method, path, headers, body and time with its
  AWS credentials. API Gateway checks the signature and the caller's `execute-api:Invoke`
  permission and answers `403` itself if either fails: the Lambda never runs. Nothing grants
  that permission yet except PowerUserAccess (your user); Reservation's role gets it in 6c.
- **DynamoDB TTL:** `expiresAt` (Unix seconds) on every item; DynamoDB deletes expired items
  in the background at no cost, so test payments disappear after 30 days.
- **The unknown outcome:** `pm_timeout` records the charge *before* holding the response back
  for 12 s, so the caller gives up while the customer has in fact been charged. The function's
  timeout is 20 s (HTTP APIs stop at 30 s).

**Problems hit:**
- An optional FastAPI header parameter needs an explicit `= None` default; without it FastAPI
  treated `Idempotency-Key` as required and answered with its own 422 instead of our
  `400 IDEMPOTENCY_KEY_REQUIRED`. Caught by a unit test.

**Verified:**
- 59 unit tests (moto; every test method, replay, key reuse, in-progress and stale-lock
  takeover, refunds and their conflicts, TTL on every item, template policy tests, OpenAPI
  drift test, the Lambda handler with an IAM request context); ruff clean; `sam validate --lint`.
- Deployed (10 resources added). e2e 8/8, signed with the developer's credentials: unsigned
  requests get API Gateway's `403`; charge → retry → lookup → refund → refund retry; decline;
  provider error leaves nothing to find; `pm_timeout` times out the client after 3 s and the
  lookup then shows `SUCCEEDED`; `pm_malformed` returns broken JSON and a retry the real
  payment. Full repo suite 59 passed; TTL `ENABLED`; no error lines in the Lambda log.

## Phase 1 – Step 6b-2a: a price on every event

**What:** events now have `price: {amountMinor, currency}`. Catalogue validates and stores it,
Mock Payment accepts the same currencies, and the organiser form and the Browse pages show it.
Deployed: Catalogue, Mock Payment, frontend.

**Design (agreed):**
- One price per place, as an integer in the currency's smallest unit; `0` = free.
- Nine currencies, those of the seed cities (GBP, EUR, USD, CAD, AUD, SGD, JPY, LKR, ZAR),
  chosen by the organiser; the form starts with the last one used.
- Required on create; locked once published (`409 PRICE_LOCKED`), like capacity, because
  Reservation will copy it with the capacity on an event's first booking (ADR 0003) instead of
  asking Catalogue on every hold. A draft without a price can't be published
  (`PRICE_REQUIRED`); events from before this step return `price: null` until the backfill.
- Planned as backend first, frontend later, but they had to ship together: the old form would
  have got a 422 on every create as soon as the API required a price.

**Concepts:**
- **Minor units / ISO 4217 exponent:** money as integers avoids float rounding, but "minor
  unit" differs per currency: pence for GBP (2 decimals), none for JPY. The frontend asks
  `Intl.NumberFormat(...).resolvedOptions().maximumFractionDigits` instead of keeping a table,
  and rounds when converting (`19.99 * 100` is `1998.9999…` in floating point).
- **A contract test between services:** Catalogue and Mock Payment can't share code, so
  `tests/contracts/test_prices.py` compares the `Currency` enums in their generated
  OpenAPI specs. A currency one sells in and the other can't charge would fail the build.

**Verified:**
- 165 Catalogue tests (create/PATCH/publish rules, free, JPY, invalid prices, null, legacy
  events), 59 Mock Payment, 101 Vitest (`lib/money.ts`, form mapping, price fields and their
  lock, prices on Browse and detail), contract test; ruff, tsc, oxlint clean.
- Deployed; repo suite 60 passed (e2e create with a JPY price, `PRICE_LOCKED` after publishing);
  the hosted site serves the new build; no errors in the Catalogue log.
- Known until 6b-2b: existing events show "Price not set" and `seed_events.py` can't create
  events (no price yet).

## Phase 1 – Step 6b-2b: seed prices and a backfill for existing events

**What:** synthetic events get realistic prices again, and the 25 events already in dev were
given prices in place by a one-off backfill, keeping their IDs. Mock Payment's amount limit now
matches Catalogue's.

**Design (agreed):**
- One set of pricing rules, `scripts/pricing.py`, used by both the seed generator and the
  backfill: a price band per genre in pounds (comedy 12–35, rock 25–90, tech summits 150–450,
  food festivals and tech meetups often free), the currency from the venue's city (GBP for an
  unknown city), rough fixed rates to make the amount look local (never used for accounting),
  then rounding to steps a box office would use (12.50, 45, ¥5,000, LKR 500).
- The price is a function of a key: the event ID in the backfill, the seed position in the
  generator. So the generator's random sequence is untouched (titles and dates are exactly as
  before; a test pins the first three titles) and a backfill rerun would pick the same prices.
- Stored events don't record their genre, so the backfill recovers the band from the title's
  keywords ("Summit", "Comedy Night", "by Candlelight"…); a test formats every genre's title
  templates with random names and checks the guess. Titles that match nothing use a general band.
- The backfill writes the table directly (there is deliberately no API to price a published
  event: `PRICE_LOCKED`), dev only, with `--dry-run`. Each `UpdateItem` has
  `ConditionExpression: attribute_exists(eventId) AND attribute_not_exists(price)`: it never
  replaces a price set since the scan, never recreates a deleted event (an `UpdateItem` on a
  missing key would otherwise create a new item), and a rerun changes nothing. `updatedAt` is
  left alone: no one edited the event.

**Concepts:**
- **Stable pseudo-random values:** Python's `hash()` of a string is salted per process
  (`PYTHONHASHSEED`), so it would give a different price on every run. SHA-256 of the key,
  read as two numbers in [0, 1), gives "random-looking but always the same".
- **Limits are part of a contract too:** Catalogue allowed prices up to 100,000,000 minor units
  but Mock Payment charged at most 10,000,000. A Colombo tech summit (LKR 180,000 =
  18,000,000 cents) could be published but never paid for. Mock Payment now accepts up to
  100,000,000, and the contract test (renamed `tests/contracts/test_prices.py`) compares the
  `maximum` of both specs as well as the currency lists.

**Problems hit:**
- Previewing the prices crashed on "Brahms & Dvořák": a Windows console using cp1252 can't
  encode `ř`. The backfill prints every title, so it now reconfigures stdout with
  `errors="replace"`.

**Verified:**
- 203 script and contract tests (pricing bands for every band × city, round amounts, stable
  per key, band recovered from generated titles, backfill planning, generator unchanged apart
  from prices); 59 Mock Payment unit tests; ruff clean.
- Dry run on dev listed 25 events, all unpriced, with sensible prices; Mock Payment deployed
  (function update only); backfill run; a second dry run found 0 without a price; the public
  API returns the prices. Repo suite 257 passed, including a new e2e charge of LKR 1,000,000.00
  (the new limit) and a 422 one unit above it.

## Phase 1 – Step 6c-1: confirm and pay, with recovery and refunds

**What:** `POST /v1/reservations/{id}/confirm {paymentMethod}` turns a hold into a confirmed
reservation, charging the price through Mock Payment. Holds now carry the price the attendee
saw, a declined card keeps the hold, an unknown payment outcome is settled later instead of
guessed, and a charge that can no longer be honoured is refunded.

**Design (agreed, see the 6c entry in CLAUDE.md's decisions):**
- **Price snapshot:** the capacity counter stores the event's price next to its capacity, and
  each hold copies it onto the reservation, so confirm charges what the attendee was shown
  even if they wait. Events without a price, unpublished events and events that have started
  get 409 `EVENT_NOT_BOOKABLE`. Counters created before prices fetch it from Catalogue once
  (`attribute_not_exists(price)`).
- **States:** HELD → `PAYMENT_PENDING` → CONFIRMED. Entering `PAYMENT_PENDING` is a
  conditional update (`status = HELD AND expiresAt > now AND paymentAttempt = previous`),
  so two confirms can't both start paying, and a hold can't expire or be released while a
  charge may be running (release → 409). There is no FAILED status: a failure goes back to HELD.
- **One Idempotency-Key per attempt**, `<reservationId>:<attempt>`. A retry of the same attempt
  can never charge twice; a new attempt after a decline gets a new key. Up to 5 attempts
  (409 `TOO_MANY_PAYMENT_ATTEMPTS`).
- **Outcomes:** 201 → one transaction (reservation CONFIRMED, counter `held-1, confirmed+1`,
  delete the active-hold guard) → 200. 402 → HELD + 402 `PAYMENT_DECLINED`. 500
  `PROVIDER_ERROR` (nothing charged) → HELD + 502. Timeout, broken body or connection error →
  re-POST once with the same key; still unknown → 202 `PAYMENT_PENDING`.
- **Recovery:** a reservation pending for over 30 s is settled by the next confirm or GET,
  looking the key up in Mock Payment: charged → confirm; not found or declined → HELD (or
  EXPIRED if the hold has run out); still in progress → left alone.
- **Compensation:** if the finishing transaction fails after a successful charge (something
  else settled the reservation in between), the charge is refunded with key
  `refund:<reservationId>:<attempt>` and the attendee gets 409 `HOLD_EXPIRED`, which says the
  payment was refunded.
- Free events confirm without a payment call. Confirming a CONFIRMED reservation returns it
  unchanged (200), so a client retrying after a lost response gets the same answer.
- `app/payments.py` calls Mock Payment with stdlib `urllib` and signs each request with
  botocore's `SigV4Auth` using the Lambda role's credentials, 5 s timeout, Lambda timeout 20 s
  (two attempts plus the rest of the request). `app/confirmations.py` holds the state machine.

**Concepts:**
- **The unknown outcome:** a timeout doesn't mean the charge failed; the provider may have
  charged and the response was lost. Retrying with a new key could charge twice, giving up
  could take money without a ticket. With an idempotency key the safe move is to ask again
  with the same key, and if that still doesn't answer, record "pending" and find out later.
- **Calling an IAM-protected API from Lambda:** Mock Payment's routes use `AWS_IAM` auth, so
  Reservation's role needs `execute-api:Invoke` on
  `arn:aws:execute-api:<region>:<acct>:<apiId>/<stage>/<METHOD>/<path>`. The policy allows
  `<apiId>/*/*/v1/payments*`: any stage and method, payment routes only. The API ID comes from
  SSM through an `AWS::SSM::Parameter::Value<String>` template parameter, which CloudFormation
  resolves at deploy time.
- **Compensation instead of a distributed transaction:** the charge and the DynamoDB write
  can't be one atomic step across two services. When the second step fails after the first
  succeeded, a compensating action (the refund) undoes the first.

**Changes from the design:**
- A hold reads the price (from the counter, or Catalogue for a new counter) before its
  transaction, so when two first holds race to create the counter, the loser now uses the
  winner's counter straight away instead of backing off. The race test was updated.
- `pm_timeout` confirms with 200 on the first call instead of 202: Mock Payment records the
  charge before it hangs, so the same-key retry replays it. The 202 path and the recovery via
  lookup are covered by unit and API tests with a fake payment client.
- "Release while pending is refused" is an API-level test, not e2e (holding a real payment
  pending long enough to race it would make the test slow and flaky).
- A refund is recorded as `refundedPaymentIds` on the reservation rather than a new status.
- The "capacity counter created" log line is only written when this call created it.

**Problems hit:**
- The first e2e run failed everywhere with no `price` in the hold response: the deploy had
  created the change set but it was never executed (the confirmation prompt wasn't answered).
  `aws cloudformation list-change-sets` showed it still `AVAILABLE`; deploying again fixed it.
- Mutation checks: making `start_payment` ignore the hold's expiry broke no test, so
  repository-level tests of each condition were added; they now catch it.

**Verified:**
- 198 Reservation unit tests (payment client: every status, retry with the same key, signing,
  timeouts; confirm: success, decline, provider error, unknown → pending, recovery each way,
  expiry, attempt cap, parallel confirms, refund on a failed finish, free events; API status
  codes; template permissions and timeout); ruff clean; `sam validate --lint` clean.
- Deployed; 9 new e2e tests against the real Mock Payment (success and a repeated confirm,
  decline then success on attempt 2, insufficient funds, `pm_error` keeps the hold,
  `pm_timeout`/`pm_malformed`/`pm_slow` each charge exactly once, free event, another user's
  reservation 403). Repo suite 266 passed. Lambda logs show only the expected warnings
  (timeout, non-JSON response, provider error) and no personal data, only IDs.
