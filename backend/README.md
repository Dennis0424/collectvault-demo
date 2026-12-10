# CollectVault backend

Run the commands below from `backend/` with Python 3.12–3.14 and uv. The project’s local Supabase stack provides PostgreSQL on port 54322, Auth and the Data API on 54321, and the verification mailbox on 54324. The web origin is `http://127.0.0.1:3000`.

## Configure the local database and API

Load credentials into the shell from private local configuration. The bootstrap helper prompts without echo when a role password is absent from the environment. Use distinct PostgreSQL passwords for the migration and runtime roles. Encode URL components if a role password contains reserved URL characters.

| Variable | Value |
| --- | --- |
| `COLLECTVAULT_DB_ADMIN_URL` | Local Supabase PostgreSQL admin URL on `127.0.0.1:54322`, used by the bootstrap helper |
| `COLLECTVAULT_MIGRATION_PASSWORD` | Password for `collectvault_migrator` |
| `COLLECTVAULT_RUNTIME_PASSWORD` | Password for `collectvault_api` |
| `COLLECTVAULT_MIGRATION_DATABASE_URL` | PostgreSQL URL for `collectvault_migrator` with the migration password |
| `COLLECTVAULT_DATABASE_URL` | PostgreSQL URL for `collectvault_api` with the runtime password |
| `COLLECTVAULT_SUPABASE_URL` | `http://127.0.0.1:54321` |
| `COLLECTVAULT_SUPABASE_PUBLIC_KEY` | The local Supabase publishable or anon API key |
| `COLLECTVAULT_SUPABASE_ISSUER` | Defaults to the Supabase URL plus `/auth/v1` |
| `COLLECTVAULT_SUPABASE_AUDIENCE` | Defaults to `authenticated` |
| `COLLECTVAULT_WEB_ORIGIN` | Defaults to `http://127.0.0.1:3000` |
| `COLLECTVAULT_CURSOR_SECRET` | Optional shared random secret for cursor validation across API restarts and processes. A fresh process key is used by default. |

Run once against a fresh local stack. The helper prepares the two logins and makes the migration login the owner of `collectvault`. Run it again with the same passwords to reproduce the setup without changing account data.

```sh
uv sync --locked
uv run --locked python -m scripts.bootstrap_local_db
uv run --locked alembic upgrade head
uv run --locked alembic current
```

Run the API from a shell with the runtime URL and Supabase settings loaded.

```sh
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

`/health/live` checks the process. `/health/ready` checks that the API login can read the migrated app table. The migration creates the account table and grants the runtime login read access and insert access to the ID and display name. Account status and moderator changes use the schema owner in local acceptance tests.

## Contract and checks

Regenerate the deterministic contract from source. Export is independent of the local services.

```sh
uv run --locked python -m scripts.export_openapi
uv run --locked python -m pytest -q
```

For the full acceptance suite, load the same runtime settings and migration URL and leave the API and Supabase stack running.

```sh
COLLECTVAULT_TEST_LOCAL=1 uv run --locked python -m pytest -q
```

The local suite creates a synthetic signup, checks that sign-in fails before verification, follows the mailbox confirmation, signs in, and exercises account bootstrap through the running API. It reads the migrated PostgreSQL state, reapplies Alembic, checks both browser roles and the Data API, and verifies that the API login cannot run schema changes. Controlled Auth responses exercise expired and foreign credentials, unverified email, and an Auth outage.


## Phase 2 catalogue and vault

On an existing Phase 1 database, load the private environment and migrate forward. The fixture command uses the migration login on the project-local PostgreSQL listener. For a new database, complete role bootstrap first.

```sh
# Use the project's private environment file if it already exists.
source .local/backend.env
uv run --locked alembic upgrade head
uv run --locked python -m scripts.import_catalog --dry-run
uv run --locked python -m scripts.import_catalog
uv run --locked python -m scripts.export_openapi
```

The default fixture `fixtures/catalog-demo-v1.json` includes two sets, five cards, six English printings, and 15 fixed, illustrative MYR observations. Each observation's source is `demo_seed`. Art is represented by null URLs. Estimates use the latest matching observation from the preceding 30 UTC calendar days, including today and day 30. Fixed demo prices age out on schedule. Older points remain available through the price history date range.

The import report shows insert, update, and unchanged counts. Dry run leaves data untouched. Reruns preserve stable IDs, and invalid versions roll back completely. To load a new version, pass `--fixture path/to/catalog-demo-v2.json`.

Start or restart the API using the command above after migrating. In CI, run `uv run --locked python -m scripts.import_catalog` after Alembic and before starting FastAPI and running `COLLECTVAULT_TEST_LOCAL=1 uv run --locked python -m pytest -q`. Use the existing OpenAPI drift step and regenerate the frontend client from `backend/openapi.json` before typechecking Web.

The Phase 2 suite checks imports, public search and date ranges, vault CRUD, and two independently verified local Supabase accounts. Pricing boundary probes use temporary PostgreSQL observations relative to the database's UTC date. They leave the versioned catalogue unchanged.

## Phase 3 marketplace and listing photos

On a disposable database, run `uv run --locked alembic upgrade head`. Revision `0003_marketplace` adds the listing, image and audit tables. Revision `0004_upload_discards` adds the private table for previously unseen upload IDs. The upgrade retains existing records and Storage objects. Start FastAPI with the runtime database URL and the existing `COLLECTVAULT_SUPABASE_URL`.

Set `COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY` in the backend process environment. It must be the service-role credential for the same local Supabase stack. The stack owner provisions the private `collectvault-listing-photos` bucket with JPEG uploads enabled. Keep this credential out of frontend configuration, logs and versioned files.

Guests see active listings. Sellers see their own inventory and moderators can look up and hide listings. FastAPI verifies image bytes, applies orientation and composites transparency against white before encoding a fresh JPEG from pixels. The stored JPEG contains the standard JFIF header and omits source EXIF and comments. FastAPI signs eligible photos for five minutes. A previously issued URL can remain valid for the rest of its lifetime after a hide.

### Discarding an upload

On an owned draft or paused listing, `DELETE /api/v1/seller/listings/{id}/images/{upload_id}` returns `204` after retiring that ID, even if the original upload has yet to claim it. Repeating an acknowledged discard returns `204`. A later PUT of that ID on the same listing returns `409 UPLOAD_ID_REUSED`. A missing listing or one owned by another seller returns `404`. A new discard on a non-editable listing returns `409 INVALID_STATE`.

Keep the recovery record until the API acknowledges discard or a fresh read finds the completed upload. An unseen discard uses neither a photo slot nor the hourly upload allowance. It keeps a marker for the life of the listing without creating a Storage object. An already claimed upload still counts toward the hourly allowance until it ages out. Cleanup retries deleting its Storage object.

### Local demo photo limits

- A verified seller can retain **40 pending or ready photos** across all their listings, with a maximum of four per listing. Ownership comes from the signed-in account UUID. PostgreSQL serializes new claims for the same seller even across API processes and restarts. At capacity, a new upload returns `409 INVALID_STATE` until removal or abandoned-upload cleanup frees a slot.
- Each seller can claim **80 new upload IDs per rolling hour**. The count uses PostgreSQL time and includes removed uploads until their hour expires. A matching retry or ready replay reuses its existing slot and does not consume another upload claim. New claims above this limit return `429 RATE_LIMITED`.
- Each API process admits **600 signed photo URLs per rolling minute for public responses** and **600 for authenticated responses**. Each URL in a batch counts separately. Seller and moderator views, photo uploads and ready-upload replays share the authenticated allowance. Responses without photos use no allowance. Both counters reset on process restart and are shared by callers in their respective scope. Signing attempts consume allowance even if a later Storage call fails. Use one process for the local demo.
- Timed rejections return `429 RATE_LIMITED` with `Retry-After` in whole seconds, plus `X-Request-ID` and `Cache-Control: no-store`. A write rejected by a local limit leaves its listing and upload state unchanged. Photo removal and cleanup do not require signing allowance.

Run cleanup from the backend with the same runtime settings. The command tombstones expired pending uploads at least 15 minutes old and retries deletion of all removed objects. It reports counts and returns a nonzero exit code if a Storage deletion batch fails. Repeat this command periodically to catch late Storage writes.

```sh
uv run --locked python -m scripts.cleanup_listing_media
COLLECTVAULT_TEST_PHASE3_STORAGE=1 uv run --locked python -m pytest -q tests/test_phase3_local.py
```

The Phase 3 suite uses two synthetic local Auth sellers and a moderator, a disposable migrated PostgreSQL database with the demo catalogue, and real local Storage. The controlled timeout and late-write cases forward actual writes to local Storage. The suite checks signed JPEG metadata, orientation and transparency, plus discard before claim, during decode and after a Storage lease. It exercises matching retries and repeats cleanup after a late Storage write.

## Phase 4 checkout and payment reconciliation

Revision `0005_checkout` adds `orders` (including the Phase 5 fulfilment columns), `reservations`, `payment_attempts`, `idempotency_keys`, `stripe_events` and `checkout_jobs`. Existing rows are unchanged. The runtime login can read these tables but cannot delete from them. It cannot update order snapshots, amounts, addresses, frozen Stripe parameters or keys. Guard triggers block a terminal order, hold or attempt from moving again, and block a Stripe session or PaymentIntent from being rebound.

### Configuration

| Variable | Used by | Value |
| --- | --- | --- |
| `COLLECTVAULT_STRIPE_SECRET_KEY` | API, worker, recovery command | Stripe sandbox secret or restricted key (`sk_test_…` or `rk_test_…`). A live key stops the process at startup. |
| `COLLECTVAULT_STRIPE_WEBHOOK_SECRET` | API | The `whsec_…` signing secret printed by `stripe listen`, or the sandbox endpoint's secret |
| `COLLECTVAULT_CHECKOUT_PAUSED` | API | `true` stops new reservations with `503 SERVICE_UNAVAILABLE`. Matching replays, order reads, cancellation, webhooks and the worker keep running. Restart the API to change it. |
| `COLLECTVAULT_WORKER_HEARTBEAT_FILE` | worker, status command | Optional. Defaults to `backend/.local/checkout-worker-heartbeat.json`. |

Without both Stripe variables, the API still serves Phases 1–3 and logs that checkout initiation is unavailable. `POST /checkout` and the webhook then return `503`. Keep the secrets in the process environment only. They are never logged, and no command prints them.

### Run the API, worker and webhook forwarding

Use three shells with the runtime database URL, the Supabase settings and the Stripe variables loaded. Do not load the migration URL.

```sh
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
uv run --locked python -m app.worker                 # stop with Ctrl+C or SIGTERM; --once does a single pass
stripe listen --forward-to http://127.0.0.1:8000/api/v1/webhooks/stripe \
  --events checkout.session.completed,checkout.session.expired
```

The worker leases one due job at a time with a fenced lease and renews it while the job is worked, so a restarted worker or a second worker is safe. Before every Stripe call it renews the lease again and stops that job if another worker holds it. It creates the Checkout Session with the attempt's frozen parameters and key `collectvault-checkout-{attempt_id}`, pinned to API version `2025-03-31.basil`. It polls open sessions about every 30 seconds, and a verified webhook wakes the job at once. Only a freshly retrieved Session and PaymentIntent can confirm payment or release a hold. A browser return, a webhook body or a local timer alone cannot.

### Read end states without secrets, URLs or addresses

```sh
uv run --locked python -m scripts.checkout_status                    # holds, due and leased jobs, heartbeat age, review list, unresolved events
uv run --locked python -m scripts.checkout_status --order-id UUID    # order, attempt, session and PaymentIntent IDs, hold, listing, job, events
```

The status command needs only `COLLECTVAULT_DATABASE_URL`. It prints identifiers, states and ages, and reports whether a checkout URL is stored only as `checkout_url_stored`. It never prints the URL itself.

### Operator recovery

An attempt with a `review_code` keeps its hold. To resolve it, name the sandbox Checkout Session from the Stripe Dashboard or the review list. The command reads the session and its PaymentIntent from Stripe, checks them against the order's frozen attempt and, with `--apply`, commits through the worker's reconciliation code in one transaction. It writes an `operator_reconciliation` audit event and wakes the job.

```sh
uv run --locked python -m scripts.reconcile_checkout --order-id UUID --session-id cs_test_... --operator NAME           # dry run
uv run --locked python -m scripts.reconcile_checkout --order-id UUID --session-id cs_test_... --operator NAME --apply
```

Exit status `0` means the result was applied or needed no change. `2` means the evidence stays in review or the session belongs to another order. `1` means a provider or setup error.

### Tests on a disposable stack

The Phase 4 suite uses a deterministic in-memory Stripe stand-in (`tests/stripe_standin.py`) that implements the adapter interface. Only the tests can reach it, so nothing calls Stripe. Its results are stand-in evidence. The real sandbox run is separate.

```sh
uv run --locked python -m scripts.disposable_stack up        # prints the private state directory
set -a; . STATE_DIR/stack.env; set +a
uv run --locked alembic upgrade head && uv run --locked python -m scripts.import_catalog
uv run --locked python -m scripts.disposable_stack api-start --state-dir STATE_DIR
COLLECTVAULT_TEST_LOCAL=1 COLLECTVAULT_TEST_PHASE3_STORAGE=1 COLLECTVAULT_TEST_PHASE4=1 uv run --locked python -m pytest -q
uv run --locked python -m scripts.disposable_stack down --state-dir STATE_DIR
```

The disposable stack runs from local Docker images with its own containers, ports, generated keys and database. It never touches the project's Supabase stack or `supabase/signing_keys.json`. `COLLECTVAULT_TEST_DB_ADMIN_URL` lets the migration tests create and drop scratch databases.

## Phase 5 fulfilment, order lists and demo summary

The order lists and shipment use the `orders` columns and indexes from `0005_checkout`. Revision `0006_account_names` only lets the API login change a member's display name (see Account names below). The schema head is `0006_account_names`.

### Order routes

| Route | Who | Result |
| --- | --- | --- |
| `GET /api/v1/orders` | Any member | Own purchases in every state, newest first by created time then ID. `OrderSummary` only, no address. |
| `GET /api/v1/seller/orders` | Any member | Own confirmed sales only, same order. `OrderSummary` only, no address. |
| `POST /api/v1/orders/{id}/ship` | Assigned seller of a confirmed order | `200 OrderDetail`. Body `{}` or `{"tracking_reference": "..."}`. |

Both lists take `limit` (1–50, default 20) and `cursor`. A cursor is bound to the list and the caller. Using it on the other list, by another member or after tampering returns `400 INVALID_CURSOR`. An unknown query key or a `limit` out of range returns `422 VALIDATION_FAILED`.

Shipment rules:

- The tracking reference is optional. It is trimmed, then must be 1–80 characters with no control characters. An explicit `null`, an empty or blank value, an unknown key or a missing JSON body returns `422 VALIDATION_FAILED`. Send `{}` to ship without a reference.
- The first accepted request writes `shipped_at` and the reference once, under the listing lock then the order lock.
- Repeating the same trimmed reference, or `{}` after shipping without one, returns `200` with the current detail and writes nothing. Matching is exact and case-sensitive.
- A different reference, or none after shipping with one, returns `409 INVALID_STATE` and changes nothing. Two concurrent different submissions commit exactly one. The database trigger keeps shipment details final as a second guard.
- The order's buyer gets `403 FORBIDDEN`. Any other member, a moderator, and the seller before confirmation get `404 NOT_FOUND`. A guest gets `401 UNAUTHENTICATED`.

### Account names

`PATCH /api/v1/me` lets a signed-in member change their own display name. Before this, every account kept the generated `Collector <hex>` name, and buyers saw that as `seller_display_name`.

- Body: `{"display_name": "..."}` (`AccountUpdate`). The name is required. It is trimmed, then must be 1–60 characters with no control characters. Any other key is refused, so `id`, `status` and `is_moderator` cannot be sent.
- Success: `200 Account` with the new name, and the same private headers as `GET /me` (`Cache-Control: no-store`, `X-Request-ID`). Sending the current name again also returns `200`.
- The name is read live when listings are served, so public listings and search show it at once. Order item snapshots never held the seller's name, so they do not change.
- The route takes no ID and changes only the caller's own row. The write matches only an active account, so an account disabled after sign-in is still refused.
- No rename limit, uniqueness rule or audit event. The spec asks for none.

| Request | Result |
| --- | --- |
| Verified member, valid name | `200 Account` |
| No token, or a bad or expired token, whatever the body | `401 UNAUTHENTICATED` with `WWW-Authenticate: Bearer` |
| First request from an account whose email is unverified | `403 EMAIL_UNVERIFIED`; no account row is created |
| Disabled account | `403 ACCOUNT_DISABLED`; nothing changes |
| Empty or blank after trimming, over 60 characters, `null`, not a string, a control character | `422 VALIDATION_FAILED`, `details.fields[].path` = `body.display_name` |
| `{}` | `422`, path `body.display_name` |
| An extra key such as `is_moderator`, `status` or `id` | `422`, path `body.<key>`; nothing changes |
| No body, or a body that is not an object | `422`, path `body` |

Revision `0006_account_names` grants the API login `UPDATE (display_name, updated_at)` on `collectvault.users`, and nothing else. `id`, `status`, `is_moderator` and `created_at` stay read-only for it, and it still cannot delete rows. The downgrade revokes the same two column rights. No table, row or constraint changes, so the upgrade keeps every row. Run `uv run --locked alembic upgrade head` with the migration login before starting the API on this code; without the grant, `PATCH /me` fails with `500` while every other route keeps working.

### Demo summary

`uv run --locked python -m scripts.checkout_status` now ends with a `demo` section, counted from stored rows only:

| Key | Counts |
| --- | --- |
| `checkout_starts` | Committed reservations (orders in any state) |
| `orders_by_status` | Pending, confirmed and cancelled orders |
| `closed_reasons` | Releases by reason: buyer cancelled, moderated, expired, setup timeout |
| `confirmed_orders`, `shipped_orders`, `unshipped_confirmed_orders` | Fulfilment progress |
| `held_reservations`, `oldest_hold_age_seconds`, `holds_past_provider_expiry` | Unresolved holds and their age |
| `review_cases` | Attempts with a review code, split into pending and terminal orders and by code |

`--order-id` also reports `shipped_at` and whether a tracking reference is stored, never the reference itself. Like the rest of the command, the output has no checkout URL, address or secret.

PRD release measures that stored rows cannot give:

- Checkout conflicts. `409 LISTING_UNAVAILABLE`, `QUOTE_CHANGED` and `IDEMPOTENCY_KEY_REUSED` write nothing.
- Starts that never reserved: quotes viewed, requests refused while paused (`503`) and validation failures. `checkout_starts` counts committed reservations only.
- Rejected webhook deliveries (`400 INVALID_WEBHOOK`) and provider retries. Those appear only in logs.
- Screenshots, two-account concurrency results and drill evidence, which are recorded by the release run itself.

### Conflicting Checkout Sessions (finding N1)

More than one session can carry an order's metadata: the bound one plus others that verified webhooks linked to the attempt. The worker then reads every known session together.

- A verified payment on the bound session confirms the order once. Every other session is recorded as a `payment_incident` audit event with its money state.
- The worker never releases the hold while sessions conflict. The attempt keeps review code `conflicting_session`, and the buyer sees the review state without a payment link.
- A paid extra session raises the code to `stray_session_paid`. Sticky codes only move up: `conflicting_session`, then `stray_session_paid`, then `terminal_contradiction`.
- Before any release, the set of known sessions is read again under the attempt lock. A webhook that links a new session must wait for that lock, so a release can never miss it.

Operator steps:

1. Find the case. In `scripts.checkout_status`, use `review[].order_status` to identify pending orders with a hold and terminal orders with an incident record. Look for `session_before_marker`, `conflicting_session` or `stray_session_paid`, or run `--order-id` for one order.
2. Dry-run the recovery command, naming any of the sessions. The report has `conflict: true` and a `sessions` list, with each session's status, PaymentIntent status and money state (`paid`, `open`, `closed_unpaid` or `unresolved`).
3. Apply it with `--apply`:
   - A verified payment on the bound session confirms.
   - If every known session is verified expired and unpaid, the hold is released. The audit basis is `verified_unpaid_every_session` and lists the other session IDs. With no bound session, the named session is bound in the same transaction.
   - Anything else returns `review` or `review_polling` with exit status `2`, and the hold stays. That covers a paid extra session, an open session and an unreadable session.
   - A session linked before the creation marker keeps the order unstarted and held. The worker parks it for investigation. A later notification wakes the worker to check again. Use the dry run to inspect provider evidence and keep the listing out of sale while the incident is investigated.
4. While a session is still open, wait for Stripe to close it, or read it again later.
5. If an extra session was paid, the hold stays permanently in review. Retire the listing through moderation and handle the extra payment in the Stripe sandbox. CollectVault has no refund flow.
6. Check the buyer and seller views afterwards.

### Overlapping workers (finding N2)

- Stripe answers a same-key create that is still executing with HTTP `409`, code `idempotency_key_in_use` ([error codes](https://docs.stripe.com/error-codes), [low-level errors](https://docs.stripe.com/error-low-level)). The adapter treats any `409` as uncertain (`ProviderAmbiguous`), never as a rejection. The worker retries the same frozen create with the same key inside the 10-minute create window, then follows the existing `creation_unknown` path.
- A later verified bind clears `creation_unknown`, `session_not_found` and `create_rejected`. That includes a `create_rejected` left by the Phase 4 worker for such a reply.
- A verified open-session read clears `session_not_found`, `provider_rejected` and `malformed_provider_object`. The worker retries reads of a bound session with backoff. Incident codes and evidence mismatches keep their review state.
- Each job has its own lease:
  - A background thread renews it every third of the lease (40 seconds by default).
  - Before each Stripe call the worker renews it again. A worker that has lost the lease stops that job without another provider call and without completing it.
  - Only a frozen process can still lose a lease. Its late writes stay fenced by the token and the aggregate locks.

### Tests on a disposable stack

```sh
uv run --locked python -m scripts.disposable_stack up
set -a; . STATE_DIR/stack.env; set +a
uv run --locked alembic upgrade head && uv run --locked python -m scripts.import_catalog
uv run --locked python -m scripts.disposable_stack api-start --state-dir STATE_DIR
COLLECTVAULT_TEST_LOCAL=1 COLLECTVAULT_TEST_PHASE3_STORAGE=1 COLLECTVAULT_TEST_PHASE4=1 COLLECTVAULT_TEST_PHASE5=1 \
  uv run --locked python -m pytest -q
uv run --locked python -m scripts.disposable_stack down --state-dir STATE_DIR
```

`tests/test_phase5_contract.py` runs offline. `tests/test_phase5_local.py` needs the stack. `tests/test_phase5_migration.py` also needs `COLLECTVAULT_TEST_DB_ADMIN_URL` from `stack.env` to create and drop scratch databases. `tests/test_phase4_migration.py` now targets `0005_checkout` by name instead of the moving head. Stripe behaviour in both comes from the stand-in, which can now hold a create in progress and answer a concurrent same-key create with the documented `409`, classified by the real adapter.

## Hosted sandbox backend

Use a dedicated Supabase sandbox, the Railway HTTPS API and the Vercel web origin. In the Supabase
Dashboard, activate an ES256 or RS256 signing key for user sessions. Set the Auth Site URL to the exact
Vercel origin, allow that origin's `/auth/callback`, and close public sign-up. Leave the Data API schemas
at their defaults and keep `collectvault` private. Retain the legacy `service_role` API key for this
backend's Auth admin and Storage requests. [Supabase JWT signing keys](https://supabase.com/docs/guides/auth/signing-keys) ·
[Auth redirects](https://supabase.com/docs/guides/auth/redirect-urls)

In **Connect**, copy either the direct PostgreSQL string on port 5432 where IPv6 is available, or the
shared **Session pooler** string on port 5432 for IPv4. Use the username as supplied for setup
(`postgres` direct or `postgres.<project-ref>` pooled). Persistent sessions and psycopg's prepared
statements need those modes. Turn on SSL enforcement and download the CA certificate from the project's
database settings. Add `sslmode=verify-full` to the connection URL. [Supabase database connections](https://supabase.com/docs/guides/database/connecting-to-postgres)

### Seed the recruiter sandbox

Use the following environment on the operator's Mac. Source secret values from the approved sandbox
without putting them in command arguments or shell history.

| Environment | Value |
| --- | --- |
| `COLLECTVAULT_SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `COLLECTVAULT_DB_ADMIN_URL` | Verified direct or session-pooler admin URL described above |
| `COLLECTVAULT_DB_SSL_ROOT_CERT` | Absolute path to the downloaded database CA certificate |
| `COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY` | The project's legacy service-role JWT |
| `COLLECTVAULT_HOSTED_SETUP_FILE` | Absolute path to a JSON file in a private, mode-700 directory outside the repository |

```sh
mkdir -m 700 -p "$HOME/.config/collectvault"
export COLLECTVAULT_HOSTED_SETUP_FILE="$HOME/.config/collectvault/recruiter-setup.json"
cd backend
uv run --locked python -m scripts.hosted_setup --project-ref "$CV_PROJECT_REF" --dry-run
uv run --locked python -m scripts.hosted_setup --project-ref "$CV_PROJECT_REF"
uv run --locked python -m scripts.hosted_setup --project-ref "$CV_PROJECT_REF" --status
```

Set `CV_PROJECT_REF` to the approved 20-character project ref. The dry run is offline. Status reads
PostgreSQL, Auth and Storage. Setup creates both DB roles, migrates to `0007_rate_windows`, imports
`catalog-demo-v1`, creates the private JPEG bucket and confirms the synthetic buyer, seller and moderator
through the Auth admin API. It seeds six active listings with one synthetic JPEG each, below the 40-photo
cap. Run it before opening the demo to users. Seeding talks directly to PostgreSQL, Auth and Storage.
FastAPI, the checkout worker and the media cleanup job can stay stopped.

The command resumes with the same mode-600 file after an interruption. Keep that file private and
separate for each project. An intact rerun leaves the rows, objects and passwords as they are. A target
with unrelated users, listings or other application data is refused. The local scripts retain their
loopback guards.

| Environment | Used by |
| --- | --- |
| `COLLECTVAULT_HOSTED_SANDBOX=true` | API. Enables PostgreSQL rate limits and requires HTTPS origins and a shared cursor secret. |
| `COLLECTVAULT_DATABASE_URL` | API, worker and operator jobs. Use the runtime login. |
| `COLLECTVAULT_MIGRATION_DATABASE_URL` | Migration and separately approved catalogue provisioning. Use the migration login. |
| `COLLECTVAULT_SUPABASE_URL`, `COLLECTVAULT_SUPABASE_PUBLIC_KEY` | API. Set the sandbox project HTTPS origin and its publishable or anon key. |
| `COLLECTVAULT_SUPABASE_ISSUER`, `COLLECTVAULT_SUPABASE_AUDIENCE` | API. Defaults are the Supabase origin plus `/auth/v1` and `authenticated`. Match the sandbox JWT configuration. |
| `COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY` | API and media cleanup. Use the sandbox's legacy service-role JWT for the private bucket. |
| `COLLECTVAULT_WEB_ORIGIN` | API. Use the exact public HTTPS web origin with no trailing slash. |
| `COLLECTVAULT_CURSOR_SECRET` | API. Same secret of at least 32 bytes on every replica. |
| `COLLECTVAULT_BROWSE_EDGE_SECRET` | API and trusted web server. Same random 32–128 character URL-safe secret. Required to give web visitors their own budgets. |
| `COLLECTVAULT_STRIPE_SECRET_KEY`, `COLLECTVAULT_STRIPE_WEBHOOK_SECRET` | Set both on the API to enable checkout. Give the worker only the Stripe sandbox key. Use the signing secret for the deployed sandbox webhook endpoint. |
| `COLLECTVAULT_CHECKOUT_PAUSED` | API. Start with `true` until the worker and sandbox webhook are checked. |
| `COLLECTVAULT_WORKER_HEARTBEAT_FILE` | Optional worker and status command setting. Set a writable path and check it from the worker service. |

For Railway, use the repository-root Dockerfile and set the health check path to `/health/ready`.
Build `COLLECTVAULT_DATABASE_URL` with the seeded `collectvault_api` password from
`role_passwords.collectvault_api`, username `collectvault_api` direct or
`collectvault_api.<project-ref>` pooled, and
`?sslmode=verify-full&sslrootcert=/tmp/collectvault-ca.pem&gssencmode=disable`. Put the CA PEM contents
in the Railway variable `COLLECTVAULT_DB_CA_PEM` and use this start command.

```sh
/bin/sh -ec 'umask 077 && printf "%s\n" "${COLLECTVAULT_DB_CA_PEM:?Set the Supabase CA PEM}" > /tmp/collectvault-ca.pem && exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --no-access-log'
```

For the browse-only launch, set `COLLECTVAULT_HOSTED_SANDBOX=true` and
`COLLECTVAULT_CHECKOUT_PAUSED=true` and leave both Stripe settings unset. The API starts, logs that
checkout initiation is unavailable, and serves browsing and sign-in. New reservations and the Stripe
webhook return 503. The seeded browse-only launch needs neither the checkout worker nor media cleanup.
Start the checkout worker and configure the sandbox webhook before enabling payment. Schedule
`python -m scripts.cleanup_listing_media` before inviting sellers to upload. [Railway start command](https://docs.railway.com/deployments/start-command) ·
[Railway health checks](https://docs.railway.com/deployments/healthchecks)

Hosted checkout allows 30 new-key submissions, 6 committed new reservations, 60 quotes, 120 status reads
and 12 cancellation requests per verified buyer per rolling minute. Committed reservation replays retain their normal
response. Public and private photo signing each have a shared PostgreSQL budget of 600 URLs per rolling
minute. If the hosted public photo budget is exhausted, listing lists and details still return `200`
with their usual metadata and an empty `photos` array. Private signing limits still return
`429 RATE_LIMITED` with `Retry-After` and rejected mutations leave their rows as they were.

### Protect public browsing

For this demo, run one Railway API process on one replica. Each process admits 60 direct public reads
and 300 verified web reads per 60-second window across the catalogue and public marketplace routes.
Each verified web visitor may use 45 reads in that window. Direct requests share one budget and cannot
choose an identity through forwarding, origin or authorization headers. Limits return `429` and
`Retry-After` before opening a PostgreSQL connection or calling Storage. The web allocation stores at
most 300 visitor keys until the next window. These are application limits that reset on process restart.

Railway's `/health/ready` shares one database probe at a time and caches its success or failure for five
seconds. Concurrent pollers receive the last result while a probe runs. Keep the Railway readiness path
available to its probes and leave intermediary HTTP caching off for it. `/health/live` uses no database.

1. Set the same `COLLECTVAULT_BROWSE_EDGE_SECRET` on Railway and in the Vercel server environment. Keep
   it out of `NEXT_PUBLIC_*`, browser headers and logs. Use a fixed Railway HTTPS upstream.
2. For server-rendered catalogue and marketplace reads, construct `X-CollectVault-Browse-Key` from
   that secret and `X-CollectVault-Client-IP` from the single Vercel ingress `x-vercel-forwarded-for`
   value. For browser-initiated public reads such as price history, use a same-origin server endpoint
   with the same header construction and only allow catalogue and public marketplace GET routes.
   Discard client-supplied CollectVault headers and build fresh ones. Forward the upstream status and
   `Retry-After`. Keep access to private endpoints on the existing authenticated path.
3. Use Vercel as the trusted viewer-facing ingress, or establish a verified trusted-proxy setup if an
   upstream proxy is required. The API accepts one literal address from the trusted caller. IPv4 or
   its mapped IPv6 form shares one key, and IPv6 visitors share their /64 network key. Missing, invalid
   or duplicate identity fields use the direct budget. Do not substitute the Vercel server address.
   [Vercel request headers](https://vercel.com/docs/headers/request-headers)
4. Configure Vercel Firewall to rate-limit per source IP before rendering or proxying public browse
   paths. Start with 60 requests per 60 seconds for `/marketplace`, the `/catalog` and `/listings`
   route families, and the public read proxy. Keep Railway's direct API budget active even when the
   web firewall is enabled. [Vercel WAF rate limiting](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting)

### Hosted setup test in CI

The setup regression provisions and tests a fresh database, so give it a second loopback stack
alongside the ordinary migrated suite. Before the full zero-skips pytest invocation and from
`backend/`, start the stack and export its state directory. Use the same pytest invocation and
JUnit skip check. Add cleanup to the job's existing exit trap.

```sh
export COLLECTVAULT_TEST_HOSTED_SETUP_STATE_DIR="$RUNNER_TEMP/collectvault-hosted-setup"
uv run --locked python -m scripts.disposable_stack up --signup-disabled --state-dir "$COLLECTVAULT_TEST_HOSTED_SETUP_STATE_DIR"
# Run the existing full backend job here with its normal stack variables.
uv run --locked python -m scripts.disposable_stack down --state-dir "$COLLECTVAULT_TEST_HOSTED_SETUP_STATE_DIR"
```

The runner needs the locally available Supabase images named in `scripts.disposable_stack`. The setup
test reads only the second stack's connection settings. Keep that stack unmigrated and keep its
credentials separate from the main suite.

The 40-photo seller cap still counts pending and ready rows on sold and moderated listings. A seller with
40 such photos cannot make room through the API. Keep the seeded demo seller below that cap. Broader use
requires a policy for retaining media on historical listings and recovering seller capacity.

After provisioning, verify hosted readiness, demo sign-in and guest marketplace photos. Rehearse
email delivery and Stripe separately before enabling those services.
