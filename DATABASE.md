# CollectVault database design

Schema `collectvault` in Supabase PostgreSQL. Alembic owns migrations. IDs are UUIDs unless stated. Times are `timestamptz` using database time and UTC. Money is a non-negative integer in sen, with currency `MYR`. Monetary columns use bigint and enforce the API cap of 100,000,000 sen per listing or per-copy cost. Text enums use checked columns. Use explicit select lists for public data.

## Relationships

```mermaid
erDiagram
    CARD_SETS ||--o{ CATALOG_ITEMS : contains
    CATALOG_ITEMS ||--o{ ITEM_VARIANTS : prints
    ITEM_VARIANTS ||--o{ PRICE_POINTS : referenced_by
    ITEM_VARIANTS ||--o{ VAULT_ITEMS : recorded_as
    ITEM_VARIANTS ||--o{ LISTINGS : offered_as
    USERS ||--o{ VAULT_ITEMS : owns
    USERS ||--o{ LISTINGS : sells
    USERS ||--o{ ORDERS : buys
    USERS ||--o{ ORDERS : fulfils
    LISTINGS ||--o{ LISTING_IMAGES : contains
    LISTINGS ||--o{ ORDERS : attempted_for
    ORDERS ||--|| RESERVATIONS : holds
    ORDERS ||--|| PAYMENT_ATTEMPTS : pays
    PAYMENT_ATTEMPTS ||--|| CHECKOUT_JOBS : reconciles
    PAYMENT_ATTEMPTS o|--o{ STRIPE_EVENTS : signals
    USERS ||--o{ IDEMPOTENCY_KEYS : issues
    ORDERS ||--|| IDEMPOTENCY_KEYS : created_by
    USERS o|--o{ AUDIT_EVENTS : acts
```

## Tables and constraints

Unmarked fields are required. Primary keys named `id` are implicit for the domain tables except where a different key is given. Mutable domain rows have `created_at` and `updated_at`. Checkout history and audit records are retained for the demo. Restrict deletes from referenced catalogue and order records.

| Table | Fields and rules |
| --- | --- |
| `users` | `id` equals verified Supabase `sub`. `display_name` (1–60 chars), `status` (`active,disabled`), `is_moderator` (default false). Account bootstrap is an upsert using a server-generated display name until the user edits it. No app passwords or email storage. |
| `card_sets` | `source_key` unique, `name`, and optional `released_on`. |
| `catalog_items` | `set_id` FK, `collector_number` (1–32 chars), `name`. Unique `(set_id, collector_number)` after fixture normalization. |
| `item_variants` | `catalog_item_id` FK, `language` (`en`), `finish` (normalized fixture value, e.g. `normal`, `holo`, `reverse_holo`), optional `rarity` and vetted `image_url`. Unique `(catalog_item_id, language, finish)`. Keep set, collector number, language and finish identity stable. A fixture revision can correct display metadata and may add new identities. |
| `price_points` | `variant_id` FK, `condition`, `currency`, `amount_minor`, `observed_on` (UTC date), `source` (`demo_seed`). Unique `(variant_id, condition, currency, source, observed_on)`. Bound amount as for listing price with zero allowed for observations. Data includes source and date on read. |
| `vault_items` | `owner_id` and `variant_id` FKs, `condition`, nullable `acquisition_cost_minor` and `note` (max 500 chars). Every row represents one copy. Unique copy IDs allow several rows with the same printing and condition. Delete only the owner's own row. |
| `listings` | `seller_id` and `variant_id` FKs, `condition`, `price_minor` (200–100,000,000), `currency`, nullable `description` (max 1,000 chars), `status` (`draft,active,paused,moderated,sold`), `version` (positive bigint, starts at 1). Seller and variant are immutable. One row represents one offered unit. Increment version for seller edits, status changes, ready-photo changes, and acquisition or release of a hold. |
| `listing_images` | `listing_id` FK, `client_upload_id`, unique `object_key`, `upload_sha256` of the original body, `object_sha256` for the normalized JPEG, persisted before its first Storage write, `status` (`pending,ready,removed`), `position` (1–4), nullable `lease_token` and `lease_until`. Unique `(listing_id, client_upload_id)` and partial unique `(listing_id, position) WHERE status IN ('pending','ready')`. Store bytes in the private bucket. Keep removed rows until demo reset for retry safety and cleanup. |
| `orders` | `listing_id`, `variant_id`, `buyer_id`, `seller_id` FKs, immutable `item_snapshot` (typed JSONB), `currency`, `subtotal_minor`, `shipping_minor` (800 for MVP), `tax_minor` (0), `total_minor`, immutable `shipping_address` (typed JSONB). `status` is `pending_payment,confirmed,cancelled`. Nullable `cancel_requested_at`, `cancel_request_reason` (`buyer_cancelled,moderated`), `closed_reason` (`buyer_cancelled,moderated,expired,setup_timeout`), `confirmed_at`, `shipped_at` and `tracking_reference` (1–80 chars). Require distinct buyer/seller and exact total arithmetic. Pair cancel-request time and reason. Enforce confirmed timestamp only for confirmed orders, closed reason only for cancelled orders, shipped time only for confirmed orders and tracking only with shipped time. |
| `reservations` | `order_id` PK/FK, `listing_id` FK, `status` (`held,consumed,released`), `provider_expires_at` and nullable `closed_at` (present only after consumption or release). Hold ownership is derived from the immutable order. Require that reservation and order reference the same listing with a composite FK to `orders(id, listing_id)`. |
| `payment_attempts` | `id`, unique `order_id` FK, `state` (`unstarted,creating,open,captured,closed_unpaid`), `create_until`, unique `stripe_create_key`, immutable `stripe_create_params` (typed JSONB), nullable `creation_started_at`, unique nullable `stripe_session_id` and `stripe_payment_intent_id`, nullable sensitive `checkout_url`, nullable `review_code`, nullable `last_checked_at`. Only assign provider IDs once, after validation. Require a session ID for `open` or `captured` and a PaymentIntent ID for `captured`. Clear checkout URL when terminal. Review can coexist with any persisted state for incident tracking. |
| `idempotency_keys` | PK `(buyer_id, key)`, with `buyer_id` FK, UUID `key`, `request_sha256`, unique `order_id` FK, `created_at`. The table is scoped to `POST /checkout`. Finalize in the reservation transaction. Use a deferred FK for the preallocated order ID so the idempotency row can be obtained first. Retain through demo reset. |
| `stripe_events` | `event_id` (Stripe ID, PK), `type`, `session_id`, nullable `attempt_id` FK, `received_at`. Store only normalized routing fields. Scope credentials and endpoint to one sandbox account per environment. Retain through demo reset. |
| `checkout_jobs` | `attempt_id` PK/FK, nullable `run_after` (null when parked), `wake_version`, nullable `lease_token` and `lease_until`, `failure_count`, nullable `last_error_code`. A wake request advances `wake_version` and moves the due time earlier. |
| `audit_events` | `id`, nullable `actor_id` FK for system action, `action`, `target_type`, `target_id`, `created_at`, sanitized typed `details` JSONB. Record moderation, verified terminal payment and release evidence, and operator reconciliation. Omit address, checkout URL and secrets. |

Use `NM,LP,MP,HP,DMG` for all condition fields. Enforce the permitted set at both the API and DB. Use UTC calendar age of 0–30 days inclusive for current reference freshness. Validate `item_snapshot`, `shipping_address` and `stripe_create_params` with typed application models before writing. The item snapshot contains variant ID, set name, card name, collector number, language, finish and condition. `shipping_address` uses the API's `ShippingAddress` shape. Store immutable provider inputs with exact return URLs, line items, amount, expiry and correlation IDs to permit byte-for-byte parameter-equivalent retries across deploys.

## Indexes and integrity

- Partial unique `reservations(listing_id) WHERE status = 'held'`. Partial unique `orders(listing_id) WHERE status = 'confirmed'`. Both protect the one-unit invariant. Include an index for open reconciliation lookup.
- Index `orders(buyer_id, created_at DESC, id DESC)` and partial `orders(seller_id, created_at DESC, id DESC) WHERE status = 'confirmed'`. Index vault ownership and seller inventory by owner, creation time and ID. Index all FKs used for joins or delete checks.
- Index active listings by `(created_at DESC, id DESC)` and by `(price_minor, id)`; add variant/condition filters and a join to the held-reservation index. Start catalogue search with a GIN text index on normalized card names and B-tree indexes for set and normalized collector number. Require case-insensitive match, all name terms for a multi-term name query, or a set-name substring or exact collector number. Add `pg_trgm` for set-name substring only if fixture query plans justify it.
- Index price reads on `(variant_id, condition, currency, observed_on DESC)` and jobs on `(run_after, attempt_id) WHERE run_after IS NOT NULL`. Use stable ties and keyset paging where defined in the API.
- Keep stock state in listing plus reservation. A listing is purchasable exactly when `status='active'` and it has no `held` reservation. A passed timestamp only schedules reconciliation. A pending order has one held reservation and one attempt with a nonterminal payment state. A confirmed order has a consumed reservation and a captured attempt. A cancelled order has a released reservation and a closed-unpaid attempt. Guard these cross-table invariants in the shared locked transition code and test them through real PostgreSQL. Database checks and uniqueness guard row-local invariants.

## Transaction and worker rules

Use `READ COMMITTED` with explicit row locking. For reserve, claim the idempotency row first, then take the listing row `FOR UPDATE`. For any transition involving an existing order, lock listing → order → reservation → payment attempt → job when needed. Determine the immutable listing ID before locking, then re-read state under the locks. Listing/media changes lock listing first and use its current state and hold. Use a bounded retry for deadlock or lock timeout when the transaction has no external side effects. All network calls happen between database transactions. [PostgreSQL row locks](https://www.postgresql.org/docs/18/explicit-locking.html) · [PostgreSQL transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html)

1. **Reserve.** Claim the scoped key with `INSERT ... ON CONFLICT DO NOTHING` and the preallocated order ID. On an existing key, compare canonical request hashes and return its order or a conflict. Lock listing, revalidate availability and quote, then insert the order, held reservation, attempt and job. Bump listing version and commit together. Rollback leaves no key and no hold. A constraint violation on a hold or sale maps to a stock conflict only when the expected constraint is the one that failed.
2. **Start or bind.** Before the first Stripe call, lock the aggregate, record `creating` plus `creation_started_at` and commit. This marker distinguishes an unstarted attempt from an ambiguous one. Persist a verified session ID and URL under the same aggregate locks. Enter `open` for a retrieved open session. With a terminal observation, bind and apply the terminal transition in one commit. Preserve evidence if the call returns after cancellation was requested.
3. **Confirm or release.** Reacquire the aggregate locks after each provider read. Compare immutable binding and current state. Confirm updates order, attempt, reservation and listing to confirmed/captured/consumed/sold in one transaction. Release updates to cancelled/closed-unpaid/released, increments listing version and leaves the previous visibility state intact. Audit both. Reapplying the same terminal result is a no-op.
4. **Lease and wake.** Lease due jobs in a job-only transaction using `SKIP LOCKED`, a fresh fencing token and a lease longer than bounded network calls. Completion updates scheduling only if the token still matches. If `wake_version` advanced during processing, preserve the immediate wake. Terminal jobs may park. A webhook received after parking can wake the job again. Commit domain transitions through the aggregate locks even when a duplicate worker observes the same evidence, and discard results that would regress state. Job locking never spans provider calls or precedes acquisition of domain locks in the same transaction.
5. **Webhook ingest.** Insert one inbox row per verified relevant event for this application. In that same transaction, wake the attempt's job when resolved. A duplicate inbox ID makes the retry a no-op. The webhook transaction never takes listing locks. An event's arrival order cannot set order state.

The complete provider state mapping, deadlines and operator recovery are specified in [WORKFLOWS.md](WORKFLOWS.md). The field format and wire enums are in [API_SPEC.md](API_SPEC.md).
