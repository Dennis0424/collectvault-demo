# CollectVault architecture

## System boundaries

Build an API-first modular monolith. Run the same Python build as an HTTP process and as a background worker. Both use the same transaction code and PostgreSQL schema. Next.js owns pages and interaction. FastAPI owns authorization, quotes, inventory, checkout transitions, order snapshots and pricing calculations.

```mermaid
flowchart LR
    Visitor["Desktop and mobile browser"] --> Web["Next.js web app"]
    Visitor --> Auth["Supabase Auth"]
    Visitor -->|"Bearer REST over HTTPS"| API["FastAPI"]
    Web -->|"Anonymous server rendering"| API
    API --> DB["Supabase PostgreSQL"]
    API --> Storage["Supabase Storage"]
    API -->|"Bounded, signed photo access"| Visitor
    Worker["Python worker, same backend build"] --> DB
    Worker --> Storage
    Worker -->|"Create, retrieve, expire sessions"| Stripe["Stripe sandbox"]
    Visitor -->|"Hosted test-card checkout"| Stripe
    Stripe -->|"Signed webhook"| API
```

| Module | Interface and ownership |
| --- | --- |
| Accounts | Verify the session, resolve the principal and permissions, and update the caller's profile. Owns `users`. |
| Catalogue and pricing | Resolve exact variants, search, import curated fixtures, and return dated price observations. Owns `card_sets`, `catalog_items`, `item_variants`, `price_points`. |
| Vault | Maintain one user's holdings and compute summary coverage using the pricing read interface. Owns `vault_items`. |
| Marketplace and media | Search listings, edit draft or paused inventory, apply visibility transitions and verify listing photos. Owns `listings`, `listing_images`. |
| Checkout and orders | Quote in MYR, reserve, finalize from provider evidence, release confirmed unpaid holds and record fulfilment. Owns `orders`, `reservations`, `payment_attempts`, `idempotency_keys`. Uses marketplace lock and transition functions inside the caller's transaction. |
| Payments | Own the Stripe adapter, durable webhook inbox, and reconciliation queue. Apply verified observations via the checkout module. Owns `stripe_events`, `checkout_jobs`. |
| Moderation | Hide inventory through marketplace and checkout transitions in one transaction and record an audit event. Owns `audit_events`. |

Keep route handlers thin. Pydantic defines input and output contracts. Use SQLAlchemy 2.0 with one unit of work per request or worker transition, short transactions, and explicit PostgreSQL locking. The HTTP handler does no Stripe mutation. The worker owns the Stripe create, status and expire calls, outside database transactions. Backend tests use the same application interfaces as routes or jobs and substitute a deterministic Stripe adapter for failure cases.

## Stack and deployment

| Layer | Choice |
| --- | --- |
| Web | Next.js App Router, React, TypeScript, Tailwind CSS and shadcn/ui. Use TanStack Query for private or interactive data and Recharts for reference series when useful. Package with pnpm. |
| API | FastAPI, Python, Uvicorn, Pydantic, SQLAlchemy 2.0, Alembic, uv and a PostgreSQL driver. Generate the TypeScript client from the OpenAPI export. |
| Platform | Supabase Auth, PostgreSQL and Storage. Stripe Checkout sandbox for one-time card payments. |
| Infrastructure | Vercel web deployment and Railway API plus continuously running worker are proposed defaults. Keep the backend and database near each other. Start with managed TLS and DNS. Docker Compose for app containers locally or in integration tests, using a local Supabase stack or a dedicated sandbox project. |
| Delivery and visibility | GitHub Actions runs validation and migrations in a dedicated deploy step. Use structured logs, counters and error tracking such as Sentry. Keep dependencies and the Stripe API version pinned by implementation. |

Keep demo, CI and developer environments isolated. Use different databases, Supabase projects or local stacks, buckets, Stripe keys, webhook secrets and cookie origins. Startup rejects live Stripe credentials, and the payment adapter rejects live-mode provider objects. Restrict demo registration and access at the hosting or identity layer as appropriate for the audience. Anonymous browsing within the demo is relative to the application account. Keep the optional outer access control away from Stripe's webhook route and test its reachability separately.

Choose a TLS-enabled PostgreSQL connection supported by the provider and driver. Allocate explicit connection budgets to API and worker. Use a migration principal with schema ownership and a less privileged runtime principal with only the required application grants. Place app tables in an unexposed `collectvault` schema, remove access for browser roles, and verify hosted API settings and grants. Use private storage for photos. Keep the signed download URL TTL to five minutes and rate limit signing. [Supabase custom schemas](https://supabase.com/docs/guides/api/using-custom-schemas) · [Supabase private downloads](https://supabase.com/docs/guides/storage/serving/downloads)

## Request and data flow

- **Public reading.** Next.js server-renders anonymous catalogue and listing pages via FastAPI. Marketplace availability and listing detail use fresh reads. Immutable or versioned catalogue metadata may be cached. Query PostgreSQL by current state and hold. Treat checkout as the authoritative availability decision.
- **Member actions.** The web client uses Supabase Auth to sign in and refresh. It sends a user access token to FastAPI in the Authorization header. Use client-side protected screens in the MVP and anonymous server-rendered pages for public discovery. Disable shared caching for responses containing member data or signed links and clear private client query caches on logout or account switch.
- **Media.** The authenticated seller submits a bounded multipart upload to FastAPI. It verifies image bytes, strips metadata and stores a normalized image in a private bucket. FastAPI checks listing visibility or ownership before signing read URLs. An issued URL may remain usable for up to five minutes after a listing is hidden.
- **Payments.** PostgreSQL commits the order, reservation, attempt and worker job together. The worker creates one hosted Stripe session. The browser is redirected after the API supplies the URL. Signed webhook signals and periodic polling wake the same reconciliation module. That module fetches provider state and commits the resulting order and inventory change atomically. [Stripe webhook delivery](https://docs.stripe.com/webhooks) · [Stripe Checkout Sessions](https://docs.stripe.com/api/checkout/sessions)
- **Pricing and import.** An operator-side import validates a versioned fixture, upserts using stable source keys and reports rejects. A dry run shows changes. Publish version changes atomically so search and price references agree. The application applies freshness and condition rules on reads. Sandbox orders never feed the pricing fixture.

## Identity and security

| Risk | Control and verification |
| --- | --- |
| Forged or stale credentials | Use Supabase asymmetric signing keys. Verify JWT signature against the configured project JWKS, algorithm allowlist, issuer, configured audience, expiry, optional not-before and UUID subject. Refresh JWKS once on unknown key ID, rate limit JWKS refreshes and fail closed if validity cannot be established. Use the authenticated Supabase user endpoint on first account bootstrap to establish email verification. Reject unverified accounts. Read account enablement and moderator grants from app data per request. Access-token expiry limits the lifetime of signed sessions after provider logout. [Supabase JWTs](https://supabase.com/docs/guides/auth/jwts) |
| Ownership bypass or data leakage | Resolve the caller from the token. Apply owner and order-participant conditions to DB reads and writes. Use separate public and private response schemas. Assign moderators through controlled operator tooling. Buyer fulfilment data is visible to the buyer and to the assigned seller after confirmation. Redact credentials, signed URLs, addresses, free-text notes and raw payment bodies in instrumentation. |
| Cross-origin or browser abuse | FastAPI accepts bearer credentials only for member operations, with an explicit CORS origin allowlist. Allow Authorization, Content-Type and Idempotency-Key, and expose X-Request-ID, Location and Retry-After to the browser. Configure Supabase callback URLs per environment and use the SDK's verification flow. Use HTTPS, a Content Security Policy, escaped user strings and allowlisted redirect destinations. Render tracking references as text. Apply request limits and enforce ownership and role checks server-side. |
| Hostile images or storage abuse | Accept JPEG, PNG or WebP up to 5 MiB and 16 megapixels. Bound concurrent decoding, reject corrupt images and normalize to a safe static JPEG with no EXIF. Use immutable, server-generated keys, bucket restrictions, per-user quotas and cleanup of abandoned writes. Keep bucket-signing credentials in the backend environment. |
| False payment signals | Verify the raw webhook body and Stripe signature using the endpoint secret before parsing or logging. Acknowledge after durable inbox and job write. Re-fetch a session and verify attempt binding, sandbox mode, amount, currency and payment evidence before committing. Render redirect returns as pending until backend status confirms. Keep checkout URLs out of logs and out of shared caches. |
| Data retention and operator access | Use synthetic recipient/address data. Set a demo reset window, document backup expiry before the demo, and limit database and Stripe dashboard access. Keep audit records and webhook identifiers throughout the demo. Account erasure and live data retention require a separate design. |

## Background processing and operations

The worker leases due checkout jobs using `FOR UPDATE SKIP LOCKED` on the job table and commits before doing network work. Short, fenced leases prevent a stale worker from overwriting job scheduling. Provider idempotency and locked domain transitions protect order state if work overlaps. Poll open sessions periodically, reconcile outstanding sessions after downtime, and retry network errors with bounded exponential backoff and jitter. Wake jobs as soon as a useful webhook or cancellation arrives. See the exact lease and release rules in [DATABASE.md](DATABASE.md) and [WORKFLOWS.md](WORKFLOWS.md). [PostgreSQL locking clause](https://www.postgresql.org/docs/18/sql-select.html)

Expose `GET /health/live` for process liveness and `GET /health/ready` for API database readiness. Keep responses free of infrastructure details. Report worker heartbeat independently so a worker outage does not block reads. Watch worker heartbeat, due-job age, webhook failures, unknown Stripe sessions, oldest unresolved hold and checkout conversion. Start demo alerts at five minutes of worker silence and any hold entering manual review. Log request, order, attempt and event identifiers with sanitized error codes. Use a synthetic read and a sandbox checkout after deploy. Keep checkout initiation behind a flag that can stop new reservations while webhook and reconciliation processes continue.

## Repository and change seams

```text
collectvault/
  AGENTS.md                  project instructions and role routing
  agents/                    role cards, rights and Muse configuration
  frontend/                  Next.js pages, features and generated API client
  backend/
    app/modules/             accounts, catalogue, vault, marketplace, checkout, payments
    app/integrations/        Stripe, Auth verification and Storage adapters
    app/worker.py            durable checkout jobs and media cleanup
    migrations/              Alembic
    tests/
  docs/                      this documentation package
  .github/workflows/         CI and deploy gates
  docker-compose.yml
```

Keep checkout and identity rules behind the REST interface so React Native with Expo can use them later. Put recognition in a separate module when there is a labelled evaluation set. A future scanner may combine crop, OCR and image similarity, return candidate variants and require user confirmation. Recognition will not need inventory locks or payment credentials. Add a licensed price importer and broader search infrastructure only when product scope and performance data warrant them.
