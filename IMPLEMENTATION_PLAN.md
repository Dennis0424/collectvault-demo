# CollectVault implementation plan

Ship in vertical slices. Start with a reproducible fixture and demo accounts, then complete the checkout and recovery gates before opening the sandbox demonstration.

## Build sequence

| Phase | Build | Exit gate |
| --- | --- | --- |
| 1. Foundation | Set up Next.js App Router, FastAPI application, Alembic, the local environments and GitHub Actions. Create the unexposed schema and migration/runtime grants. Integrate verified Supabase sign-in and `GET /me`. Export OpenAPI and generate a typed client. | Empty database migrates to head. A demo member can bootstrap and view the account. Invalid and cross-environment credentials fail. The browser roles cannot query application tables. CI fails on stale generated client. |
| 2. Catalogue, pricing and vault | Import stable Pokémon variants and dated illustrative observations. Add public search, exact-printing routes and price series. Add private vault CRUD, known-cost totals and price coverage. Create narrow and wide page foundations. | Import is repeatable by stable keys. Search resolves card name, set and number. A private vault change updates the summary. Different condition and stale data return unpriced. CV-01 through CV-04 pass for the catalogue and vault surfaces. |
| 3. Marketplace, media and moderation | Add seller drafts, verified photos, status changes and versions. Build browse and detail pages. Add moderator lookup and hide. Stand up Storage cleanup. Exercise two sellers and a moderator. | Photos remain private until eligible for signing. Conflicting edits and invalid images fail. Hidden listings disappear as designed. CV-05 and the visibility portion of CV-09 pass. |
| 4. Checkout and reconciliation | Add quote, idempotency, holds and order snapshots. Build the Stripe adapter, durable job lease, normalized webhook inbox, status UI and cancellation. Implement the atomic captured and closed-unpaid transitions, review path and operator recovery command. | Deterministic races pass on PostgreSQL including crash recovery. In the real Stripe sandbox, run success, decline then retry, and cancel or expire. Observe each session, order and inventory end state. CV-06 and CV-07 pass, with evidence for every release condition used by the MVP. |
| 5. Fulfilment and demo release | Build buyer order history, confirmed seller sales and simulated shipping. Finish responsive, keyboard and recovery states. Rehearse Stripe and worker incidents. Run staging migration and end-to-end smoke tests. | CV-01 through CV-10 pass end to end. The operator can stop new checkout, restore processing, reconcile an outstanding hold and verify buyer and seller views using the evidence recorded below. |

## Test layers and cases

| Layer | Tools | Coverage |
| --- | --- | --- |
| Pure logic | Pytest and Vitest | Sen arithmetic and serialization, condition/price freshness, null versus zero cost, quote/version checks, auth error mapping, order display, cursor rules and status precedence. |
| Database and API integration | Pytest with PostgreSQL and independent SQLAlchemy sessions | Migration from empty and prior fixture schema, FK and partial unique constraints, account and role matrix, cross-account denials, optimistic updates, photo state and checkout transaction tests. Use PostgreSQL for locking. |
| Generated contract | FastAPI OpenAPI export and TypeScript typecheck | All endpoints, schema examples, headers, enums, error codes, nullability and generated client drift. Validate body and response examples, including unknown fields and precise status codes. |
| Browser | Playwright | Guest browse, verified sign-in, vault and seller actions, checkout retry/return, buyer history, seller ship, keyboard navigation and narrow/wide layouts. Use deterministic payment responses in CI and a separate real sandbox run in staging. |
| Integration sandbox | Stripe sandbox/CLI and isolated Supabase project | Real signed webhook round trip, hosted checkout, the chosen MYR amounts and settings, hosted expiry and cancel behavior, fresh provider retrieval, late notification recovery and Storage access from the browser. |

### Required concurrency and failure checks

Run races with barriers and independent PostgreSQL sessions. Assert the stored rows, public availability and API responses after both callers finish.

| Scenario | Required result |
| --- | --- |
| Two buyers reserve one listing simultaneously | One 202, one 409, exactly one held reservation, one order and one create job. |
| Same buyer retries same key simultaneously; then uses a changed body | One order and attempt. Matching replay returns 200 with the same ID. Changed body returns 409. A rolled-back request leaves neither key nor hold. |
| Edit, pause, photo publish or moderation races with checkout | Listing lock and version checks decide which transaction wins. The snapshot and public state reflect that order. Moderation during a hold queues reconciliation while keeping the hold. |
| Crash after reserve, job lease, creation marker, or Stripe acceptance before local bind | Worker restarts safely. A never-started attempt can close at the create cutoff. A started attempt uses the same Stripe key and parameters in its bounded retry window. A matching event can recover an unbound session. |
| Two workers, expired lease or a wake during processing | A stale worker cannot overwrite the new job schedule. The newer wake is preserved. Overlapping work creates at most one provider session and one final order transition. |
| Invalid signature, duplicate event, multiple IDs or out-of-order events | Invalid input has no payment side effect. First valid receipt is durable before acknowledgment. Fresh provider retrieval and row guards make duplicate or reordered evidence harmless. |
| Payment versus cancellation, expiry or moderation | Verified capture consumes the hold and sells once. Verified non-payment releases once. Neither a local timer nor an expire-call timeout enables resale. A moderated listing stays out of public results. |
| Bad amount, currency, metadata, missing webhook, expired unresolved attempt | Incorrect evidence never confirms or releases. With a missed webhook, polling reaches the same verified outcome. Lost create response past the retry cutoff leaves the hold in review until operator evidence arrives. |
| Lost image upload response, duplicate upload, oversized input and abandoned write | Same bytes and UUID converge on one image. Different bytes conflict. Invalid content never becomes ready. Removed or abandoned objects are eventually cleaned up, including a late storage write. |
| Two shipment submissions | Same reference is idempotent. Different references cannot overwrite the committed value. Unauthorized users receive no order detail. |

## Acceptance traceability

| Requirement | Evidence to retain |
| --- | --- |
| CV-01, CV-04 | Fixture/import report, search and condition/date tests, price-source screenshot |
| CV-02, CV-03 | Authorization matrix and private-vault E2E, including null cost and duplicate copies |
| CV-05, CV-09 | Seller and moderator E2E, upload conflict test, signed media access check, hide/payment race result |
| CV-06, CV-07 | Two-account race results, replay results, real sandbox capture and closure, webhook and job recovery drill |
| CV-08 | Buyer and seller E2E, shipment replay test, unchanged order snapshot after mutable catalogue metadata changes |
| CV-10 | Playwright captures and keyboard walkthrough at 360 px and 1440 px with checkout return state |

## Release checklist

- Pin dependencies and Stripe API/event versions. Export OpenAPI and run the generated-client check. Apply Alembic migrations in one deploy job using the migration principal. Verify successful migration on a disposable copy before staging deployment.
- Provision demo Auth, verified accounts, a moderator, the private photo bucket, stable fixtures and isolated Stripe sandbox keys. Configure exact web origins and Auth redirect URLs. Send test credentials through the chosen private route and keep secrets out of the repo.
- Check background worker heartbeat, job queue age and sandbox webhook delivery. Confirm the live-mode guard. Verify data redaction in logs, request tracing and synthetic-only shipping instructions on forms.
- Run the complete CV checklist using at least two members. Record the code revision, fixture version, sanitized Stripe event and order IDs, responsive checks and worker recovery evidence without addresses or secrets.
- Rehearse pausing new checkout through its feature flag while continuing reconciliation. Exercise the restricted recovery command. Prefer compatible application rollback or a forward schema fix. Preserve existing holds and audit state during deployment recovery.

## Decisions to revisit

Confirm the intended audience and data/image permissions before exposing the sample catalogue. Establish the commercial merchant model, applicable obligations and support policy before planning live payments or shipping. Evaluate AI recognition with a labelled sample and user confirmation once the web MVP is stable. Start React Native/Expo after the existing REST contract and mobile-web flow are stable. Use demo feedback to prioritize watchlists, offers or vault-to-listing links.
