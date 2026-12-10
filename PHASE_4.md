# Phase 4 · Checkout and payment reconciliation

**Complete locally · 4 December 2026.** Independent review passed the frozen build on CV-06, CV-07, the payment part of CV-09 and all eleven exit checks, with no blocker. In the real Stripe sandbox a success, a decline then retry, a cancel, a decline then cancel, both kinds of natural expiry and a payment that beat a moderator hide each ended in the expected order, hold and listing state. All 101 backend checks and 54 browser cases passed on the frozen files. Six non-blocking findings are carried forward, two of them in payment reconciliation. The Verifier could not rerun the full suites itself, so those rest on the lead's logs. Hosted GitHub Actions has not run. Phase 5 covers fulfilment and demo release.

The [review packet](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase4-review-FQ51lv0q/LOCAL_RESULTS.md) identifies the 165 reviewed files, manifest `ab0a9e4d…f1d4`, and links to the backend, browser and real sandbox evidence.

The journey for this phase: a signed-in buyer reviews the exact card and total, reserves it, pays on Stripe's hosted sandbox page and returns to an order page that shows the backend's verified result. Only one buyer can hold a listing. Stock is released only after Stripe confirms non-payment or the system proves that no payment session was started.

**Base.** The independently passed Phase 3 build, manifest `05d6248a…cd6d`, frozen in the [Phase 3 review packet](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase3-corrected-g8B53fad/LOCAL_RESULTS.md).

| Owner | Work | Evidence for acceptance |
| --- | --- | --- |
| API and Data Engineer | Migration for orders, holds, payment attempts, idempotency keys, webhook inbox and jobs. Quote, reserve, order status, cancel and webhook routes. Stripe adapter, checkout worker, shared reconciliation, review path, operator recovery command and the checkout pause flag. Holds applied to listing visibility, seller edits and moderator hide. | Upgrade from Phase 3 preserving its data. On PostgreSQL with independent sessions, pass the races and crash-recovery cases in rows 1–8 of the [required checks](IMPLEMENTATION_PLAN.md). These use a deterministic stand-in for Stripe. |
| Web Engineer | Buy action on the listing page, `/checkout/[listingId]` review and address form, `/orders/[id]` status, pay, cancel and Stripe return. | At 360 and 1440 px, cover each checkout state, a changed quote, a lost reply retried with the same key, cancellation and keyboard use, with controlled responses. Then run against the real local API. |
| Lead | Local integration, the checkout worker, Stripe CLI webhook forwarding and the real sandbox run. Earlier-phase regressions on the integrated build. | In the real Stripe sandbox: a success, a decline then retry on the same session, and a cancel or expiry. Record each session, order and listing end state without secrets, checkout URLs or addresses. |
| Verifier | Independent review of the frozen candidate | Report CV-06, CV-07 and the payment part of CV-09 against the source and observed results, separating stand-in evidence from real sandbox evidence. |

Use the [implementation plan](IMPLEMENTATION_PLAN.md), [API contract](API_SPEC.md), [database rules](DATABASE.md) and [checkout workflow](WORKFLOWS.md).

## Scope

In this phase: `GET /listings/{id}/quote`, `POST /checkout`, `GET /orders/{id}`, `GET /orders/{id}/checkout`, `POST /orders/{id}/cancel` and `POST /webhooks/stripe`.

Left for Phase 5: `GET /orders`, `GET /seller/orders`, `POST /orders/{id}/ship` and the `/orders`, `/seller/orders` pages. The `orders` table is created in full now, so Phase 5 needs no reshaping of it.

## Exit checks

- Two buyers competing for one listing produce one hold and one conflict. A retried request with the same key and body returns the original order. A changed body under the same key conflicts.
- A Stripe success confirms one order and sells one listing. A browser return alone leaves the order pending.
- Duplicate, delayed and out-of-order payment events cause no second change. An invalid signature has no effect.
- A cancelled or expired attempt releases stock only after verified non-payment or proof that session creation never started. Payment wins if Stripe confirms it during a cancellation.
- A decline allows another try on the same open session.
- A moderator hide during a hold keeps the hold until payment is reconciled.
- Unresolved or conflicting evidence keeps the hold and is visible to the operator. The recovery command resolves it through the same reconciliation code.
- A worker crash at each step restarts safely and creates at most one Stripe session and one final order change.
- Pausing checkout stops new reservations while replays, status reads, cancellation, webhooks and reconciliation continue.
- Phase 1 to 3 checks still pass on the integrated build.

## Sandbox access

The real run uses a Stripe sandbox secret key, stored outside the project and used only by the lead. On 4 December 2026 a read-only balance call confirmed that the key is in test mode on a MYR account. The API refuses to start with a live key and rejects live-mode objects. All customer details are synthetic. No real money moves.

## Carried in from Phase 3

- The two held-listing browser cases used a simulated hold. This phase replaces them with a real one.
- The photo-link limit is per API process. It stays as documented until hosting.

## Local integration · 4 December 2026

The shared local database upgraded from `0004_upload_discards` to `0005_checkout` with the API and media worker stopped. Row counts and content hashes of all ten earlier tables matched before and after. The six new tables started empty. The API, checkout worker, media worker and Stripe webhook forwarding then started with the sandbox credentials held only in their process environments.

The lead reran the full backend suite on a disposable stack: 101 of 101 passed, with a deterministic stand-in for Stripe. The disposable containers were removed and the project's Auth key file was untouched.

Checks against the real Stripe sandbox so far, driven through the API with synthetic accounts:

| Check | Observed |
| --- | --- |
| Session creation | Stripe accepted the pinned API version and the frozen parameters. The order reached `ready` with an HTTPS link on `checkout.stripe.com`, expiring 45 minutes after the reservation. A replay with the same key returned 200 and the same order. |
| Buyer cancellation | 202, then the worker expired the real session, Stripe sent a signed `checkout.session.expired`, and the order closed as `buyer_cancelled`. The hold was released and the listing returned to the marketplace. |
| Moderator hide during a hold | The seller's edit was refused with `409 INVALID_STATE`. The hide returned 200 and the listing left public pages at once. The hold stayed until Stripe confirmed the session expired unpaid, then the order closed as `moderated` and the listing stayed hidden. |
| Duplicate and forged webhooks | Stripe resent a real event: 204, one stored event, no change. A forged signature and a missing signature each returned 400 and changed nothing. |

Evidence is in the [integration folder](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase4-integration-UycGodsc). It holds identifiers and states only.

## Real sandbox payments · 4 December 2026

The web engineer moved the web app onto the generated client and rebuilt it on Node 24.23.0. That build has served port 3000 since 15:36:57 +08. The lead then drove these through the browser as a signed-in synthetic buyer, paying on Stripe's hosted sandbox page with Stripe's published test cards.

| Scenario | CollectVault end state | Stripe end state |
| --- | --- | --- |
| Success | Order `confirmed`, attempt `captured`, hold `consumed`, listing `sold`. The page showed "Payment confirmed" on return. | Session `complete` and `paid`. PaymentIntent `succeeded` for MYR 39.10. |
| Return without paying | Order stayed `pending_payment` with the hold kept. The page still offered payment. | Session `open` and `unpaid`. |
| Decline, then retry | After the decline the order stayed pending and held. After the retry on the same page: order `confirmed`, listing `sold`. One session for the order. | The same session. One failed charge (`card_declined`), then one succeeded, for MYR 40.20. |
| Buyer cancellation | Order `cancelled` as `buyer_cancelled`, attempt `closed_unpaid`, hold `released`, listing available again. | Session `expired` and `unpaid`, no PaymentIntent. |
| Natural expiry (reserved through the API) | Left unpaid with no cancel request, the order stayed pending and held for the full 45 minutes. One second after Stripe's notification it closed as `expired`, the hold was released and the listing was public again. | Stripe expired the session itself: `expired` and `unpaid`, no PaymentIntent. |
| Decline, then cancel | After the decline the order stayed pending and held. After the cancel: order `cancelled` as `buyer_cancelled`, hold `released`, listing available again. | Session `expired` and `unpaid`. Stripe cancelled the PaymentIntent, with one failed charge (`card_declined`) and nothing received. |
| Paid with the worker stopped, then hidden by a moderator | With no worker the paid order stayed pending and held. The hide took the listing off public pages and added a `moderated` cancel request. After the worker restarted the payment won: order `confirmed`, hold `consumed`, listing `sold` and still off public pages. Buyer and seller can read the order. | Session `complete` and `paid`. PaymentIntent `succeeded` for MYR 35.60. One session. |

Each end state arrived through a real signed Stripe notification and a fresh read of the session by the worker.

Further checks on the real stack, driven through the API with synthetic accounts:

| Check | Observed |
| --- | --- |
| Two buyers, one listing | One 202 and one `409 LISTING_UNAVAILABLE`, one hold. The loser could not read or cancel the winner's order. |
| Same key | Sent twice at once: both 200 with the same order. Changed body: `409 IDEMPOTENCY_KEY_REUSED`. |
| Rejections | Own listing `403 SELF_PURCHASE`. Stale version or lower total `409 QUOTE_CHANGED`. Missing or non-v4 key and a bad postcode `422` with the field path. None left a hold. |
| Duplicate payment event | Stripe resent the real `checkout.session.completed`: 204, no change. |
| Recovery command | Dry run on a confirmed order: no change, exit 0. With another order's session: refused, exit 2, also with `--apply`. |
| Checkout paused | New reservation `503 SERVICE_UNAVAILABLE`. A replay of a committed key returned 200, the order stayed readable, cancellation was accepted and settled, and Stripe notifications were still stored. |
| Worker killed | With no worker a new order stayed `preparing` and held. After restart it reached `ready` with one session. Killed again, a cancellation was accepted but nothing was released until the restarted worker verified the session with Stripe. |

Not exercised against real Stripe, covered by the stand-in tests only: the sub-second race between a payment and a buyer's cancellation, a session creation reply lost past the cutoff and its operator recovery, mismatched amount or currency, and out-of-order events.

## Browser regressions on the integrated build

The first run gave Phase 3 14 of 16. The failing case at both widths expects two listings on the first results page. Listings left active by the Phase 4 real-API suite had pushed one onto page 2. Paging itself was correct: every page for all three sorts returned each listing once, in order.

The web engineer changed three test files only. The ordering checks now follow the result pages, and each real-API test cancels its order and pauses its listings when it ends. The lead paused the 22 listings already left behind, through the seller API.

On the frozen candidate, Node 24.23.0: Phase 3 16 of 16, Phase 4 real API 6 of 6, Phase 4 controlled 22 of 22, earlier phases 8 of 8 and 2 of 2. A clean copy of the frozen files installed, matched the generated client, type-checked and built. The backend suite passed again, 101 of 101.

## Independent verdict · 4 December 2026

The Verifier reviewed the frozen build read-only and found no blocker. All 165 file hashes matched manifest `ab0a9e4d…f1d4` in the review packet and in the project, before and after the review. The full report is the [verdict](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase4-verdict-wIW1EFo7/VERDICT.md).

| Check | Verdict | Basis |
| --- | --- | --- |
| CV-06 Quote and reserve | Pass | Race and replay on the real stack and in the backend suite. Changed quote and totals in the browser suites and the source. |
| CV-07 Sandbox checkout and recovery | Pass | Real sandbox for success, return alone, decline and retry, and every release. Ambiguous evidence is stand-in only. |
| CV-09 payment part | Pass at the API | Real sandbox for a hide during a hold, unpaid and paid. The seller's order page is finding N3. |
| Race, replay, changed body | Pass | Real stack and stand-in. |
| Success confirms once, return alone stays pending | Pass | Real sandbox and source. |
| Duplicate, delayed, out-of-order events, invalid signature | Pass | Real sandbox, except out-of-order, which is stand-in. |
| Release only after verified non-payment, payment wins | Pass, with N1 | Real sandbox. The buyer-cancel race is stand-in. |
| Decline allows a retry on the same session | Pass | Real sandbox. |
| Moderator hide during a hold | Pass | Real sandbox and stand-in. |
| Unresolved evidence keeps the hold, recovery uses the same code | Pass, with N1 | Stand-in and source. Real runs covered the dry run and a refusal. |
| Worker crash at each step | Pass, with N2 | Stand-in. Real sandbox for a kill before creation and while open. |
| Pause stops new reservations only | Pass | Real stack and stand-in. |
| Phases 1 to 3 still pass | Pass | The lead's logs and the Verifier's partial rerun. |
| No secrets, payment links or addresses, live mode refused | Pass | The Verifier's own scans, source and contract tests. |

The Verifier's sandbox blocked Docker and local connections. It reran 39 backend checks that need no stack, the client drift check and the typecheck. The full backend suite, the browser suites and requests to the running services rest on the lead's logs.

### Findings carried forward

None of these block Phase 4. The first two should be fixed before anything is shared or hosted.

| # | Owner | Finding |
| --- | --- | --- |
| N1 | API and Data Engineer | If a second Stripe session carries the same order's details, the job flags it but can still release the card from the first session alone. CollectVault cannot create such a session itself. While the flag is set, keep the hold and leave release to the operator. `reconcile.py:353-359` |
| N2 | API and Data Engineer | With more than one worker and slow Stripe calls, two workers can send the same create at once. Stripe's conflict reply puts the order into review and a later success does not clear it. Money and stock stay safe. Treat that reply as uncertain, or lease one job at a time. `worker.py:29`, `reconcile.py:391-394` |
| N3 | Web Engineer | The seller of a confirmed order sees "Order not found" on the order page, because the page first calls a buyer-only status check. The API serves the order to the seller. Belongs with the Phase 5 seller views. |
| N4 | Web Engineer | After a real payment whose confirmation is delayed, the page still says "Ready for payment" with Pay and Cancel. The payment still counts. Belongs with the Phase 5 recovery states. |
| N5 | Web Engineer | After an uncertain reply, "Edit details instead" drops the only link to an order that may exist. Until order history exists, that card can stay held for up to 45 minutes. |
| N6 | Lead | Evidence gaps. Answered after the verdict, below. |

Also carried forward:

- Stand-in evidence only: the sub-second race between a payment and a buyer's cancellation, a lost session creation reply past the cutoff and its recovery with `--apply`, wrong amount or currency, and out-of-order events.
- Eleven synthetic moderator accounts from test runs before Phase 4 remain in the local database. Remove them in the Phase 5 demo reset.
- The checkout routes have no rate limit, and the API export lists no 429 for them.
- Hosted CI has not run. Live mode is out of scope.

### After the verdict

These answer finding N6. They are in `post-review/` in the review packet and were not part of the review.

- **Earlier freeze.** The hash list of the freeze the first payments ran on, manifest `31fac409…b099`. Only three browser test files differ from the final one.
- **Sessions per order.** Every order has one attempt and at most one Stripe session. The count of 5 in scenario B covered all orders at that time.
- **Phone width.** A real success payment at a 360 px viewport: the listing, checkout and order pages had no sideways overflow, and the order ended `confirmed` with the listing `sold` and one paid session for MYR 41.30.
- **Decline, then natural expiry.** A declined card, then no action. The order stayed pending and held for the full 45 minutes. Stripe then expired the session and cancelled the PaymentIntent itself. One second after the notification the order closed as `expired`, the hold was released and the listing was public again.

After the verdict the lead confirmed that the project files still match the reviewed manifest and that the running API serves the reviewed contract.

## Local state after this phase

The API, the checkout worker, the photo worker and the Stripe notification forwarder are still running, with the sandbox credentials only in their process environments. The Stripe CLI was installed with Homebrew for the forwarder. Two synthetic listings titled "Phase 4 sandbox" remain active for a manual try. See [Local sandbox checkout](README.md#local-sandbox-checkout).
