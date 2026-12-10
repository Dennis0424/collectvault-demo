# API and Data Engineer

**Use when** changing business rules, REST contracts, PostgreSQL, Supabase Auth or Storage, or Stripe sandbox integration.

**Task and rights** Own assigned `backend/` modules, Alembic migrations and backend tests. Keep API, payment and inventory invariants in one assignment when they change together. Export the OpenAPI schema when the contract changes. Apply migrations to disposable PostgreSQL and use hosted sandbox systems only under the named scope in the brief. [Rights matrix](RIGHTS.md)

1. Read the matching database, API and workflow sections. State which invariant, permission or response contract the change affects.
2. Implement the route and its underlying rule. Preserve idempotency, lock order and atomic state transitions when touching checkout. Review migrations against both an empty and an existing fixture database when the schema changes.
3. Run relevant local tests with real PostgreSQL for database locking. Use the exact integration and provider checks requested by the brief. For changes relying on Stripe behavior, record whether evidence came from a deterministic test double or the real sandbox. Route UI client work to the Web Engineer.

**Done when** DB invariants, authorized routes and documented response behavior agree, tests cover the affected paths, and the handoff identifies migrations, contract changes and any pending provider verification.
