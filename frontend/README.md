# CollectVault web

The Phase 1 journey starts at `/`. A member creates an account at `/sign-up`, opens the confirmation link in the same browser, and continues from `/auth/callback` to `/account`. Returning members use `/sign-in`. Supabase manages the session and FastAPI returns the account details.

## Local setup

Start the lead’s local Supabase stack from the project root with `make services`. Start FastAPI using the [backend setup](../backend/README.md) and confirm its readiness endpoint at `http://127.0.0.1:8000/health/ready`.

Use Node `24.23.0` (see `.node-version`). From `frontend/`:

```sh
npx --yes pnpm@10.34.9 install --frozen-lockfile
cp .env.example .env.local
```

With the stack running, run `npx --yes supabase@3.5.0 status` from the project root. Set `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` in `frontend/.env.local` to the local publishable key or local anon key. The example supplies the loopback URLs. The publishable key is browser configuration. Keep service credentials in the backend environment.

Use `http://127.0.0.1:3000` for the web app and `http://127.0.0.1:54324` for the local confirmation inbox. The exact Auth callback is `http://127.0.0.1:3000/auth/callback`. Use synthetic email addresses. Finish the confirmation in the browser that started signup so the SDK can complete the [PKCE exchange](https://supabase.com/docs/guides/auth/sessions/pkce-flow).

```sh
npx --yes pnpm@10.34.9 dev
```

For a production build on localhost, stop the dev server before running:

```sh
npx --yes pnpm@10.34.9 build
npx --yes pnpm@10.34.9 start
```

Next.js reads the public environment variables at build time. Rebuild after changing them.

## Recruiter sandbox

Use `/marketplace` on the final public HTTPS web origin for the application link. Guests can browse active demo listings and open listing details. Before sharing the link, verify that seeded inventory and its signed photos load in a fresh phone browser.

Set both build-time environment variables to `true` on Vercel for the browse-only launch.

| Variable | Launch value | Effect |
| --- | --- | --- |
| `NEXT_PUBLIC_COLLECTVAULT_SIGNUP_CLOSED` | `true` | Shows invitation-only account guidance and sends guests to the marketplace. Provisioned members can sign in. |
| `NEXT_PUBLIC_COLLECTVAULT_CHECKOUT_PAUSED` | `true` | Shows that buying is off and removes reservation and payment actions. Members can still view and cancel existing orders. |

Unset either variable or set it to `false` for the current local behavior. Rebuild after a value changes. Keep public sign-up disabled in Supabase Auth and set `COLLECTVAULT_CHECKOUT_PAUSED=true` on the API as well. Supabase and the API enforce these restrictions for all clients.

- Set `NEXT_PUBLIC_API_ORIGIN` to the hosted API HTTPS origin, `NEXT_PUBLIC_SUPABASE_URL` to the sandbox Supabase project URL, and `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` to that project's browser key. The web runtime must be able to reach the API to render public pages. Match the API's `COLLECTVAULT_WEB_ORIGIN` to the exact web origin for browser requests. Keep service keys in backend configuration.
- Set the Supabase Auth Site URL to the final web origin and allow the exact `/auth/callback` URL on that origin. Before opening public sign-up, configure an authorized sender and SMTP delivery, keep email confirmation enabled, and check that a confirmation email arrives and completes. The confirmation screen links to the development inbox only when both the page and Auth use loopback hosts. An expired code or a different browser can prevent automatic sign-in after Supabase has already confirmed the email.
- Hosted account recovery remains pending. For a public sign-up flow, add a resend-confirmation path and a password reset request and completion flow with a dedicated allowed redirect. Use generic request acknowledgements and test expired and reused links. Browsing the demo starts without either flow.
- Provision active synthetic listings and public-read signed photo URLs in the hosted sandbox. The existing demo setup script targets the local gateway. If checkout is enabled, rehearse the sandbox worker, webhook delivery, checkout pause and operator reconciliation on the hosted target first.

### Public browse protection

Vercel server-renders the catalogue and marketplace and proxies browser reads under `/api/browse/`. The proxy accepts GETs for catalogue sets, printings, prices and public listings only. Responses carry the API status, request ID and `Retry-After` with caching disabled. A listing without signed photo URLs still shows its printing, condition, seller and price. Authenticated operations keep their existing API path.

1. Set `NEXT_PUBLIC_API_ORIGIN` to the exact Railway HTTPS API origin. Use Vercel as the viewer-facing ingress and expose its system environment variable `VERCEL=1` to the deployment. Set `COLLECTVAULT_BROWSE_EDGE_SECRET` to the same URL-safe secret of 32 to 128 characters in the Vercel server environment and Railway API environment. Keep the value out of public build variables. Supabase Storage signing credentials stay on the API.
2. The web server uses the single Vercel-provided `x-vercel-forwarded-for` address to construct the visitor header. It builds the key and visitor headers itself. A missing or invalid hosted identity or configuration returns an unavailable response before calling the API. Verify the viewer address before adding any proxy in front of Vercel. Keep Railway at one replica and one API process for its in-memory limits, with `/health/ready` as the readiness probe.
3. In Vercel Firewall, set a rate-limit rule keyed by source IP for request paths matching `^/(marketplace|catalog|listings|api/browse)(/|$)`. Use 60 requests per 60 seconds and deny above the limit. Confirm that the project plan supports the rule and that the rule runs before rendering or proxying. Railway separately limits direct API traffic and allows at most 45 verified reads per visitor out of its 300 verified web reads per minute. [Vercel request headers](https://vercel.com/docs/headers/request-headers) · [Vercel Firewall rate limits](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting)
4. On the approved hosted target, verify distinct viewer addresses on server-rendered and proxied reads, and verify that caller-supplied forwarding headers cannot replace the trusted address. Check that the limit affects the intended visitor, signed photos load normally, and guests can still read card details when photos are unavailable. Check phone and desktop widths and confirm that direct API reads and readiness retain their limits.

The controlled recruiter browser checks use the Phase 5 stand-in on dedicated local ports and run at 360 and 1440 px. Use a fresh shell with synthetic values for each build.

```sh
export NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=synthetic-demo-publishable-key
export NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:55426
export NEXT_PUBLIC_API_ORIGIN=http://127.0.0.1:8196
export COLLECTVAULT_PHASE5_WEB_PORT=3196 COLLECTVAULT_PHASE5_STUB_PORT=8197
export COLLECTVAULT_RECRUITER_DEMO=1
npx --yes pnpm@10.34.9 build
COLLECTVAULT_TEST_LOCAL_INBOX=1 npx --yes pnpm@10.34.9 test:e2e tests/recruiter-demo.spec.ts

export NEXT_PUBLIC_SUPABASE_URL=https://auth.collectvault.test
export NEXT_PUBLIC_API_ORIGIN=https://api.collectvault.test
npx --yes pnpm@10.34.9 build
COLLECTVAULT_PHASE5=1 npx --yes pnpm@10.34.9 test:e2e tests/phase5.spec.ts tests/recruiter-demo.spec.ts tests/recruiter-launch.spec.ts

export NEXT_PUBLIC_COLLECTVAULT_SIGNUP_CLOSED=true
export NEXT_PUBLIC_COLLECTVAULT_CHECKOUT_PAUSED=true
npx --yes pnpm@10.34.9 build
npx --yes pnpm@10.34.9 test:e2e tests/recruiter-launch.spec.ts
```

The launch tests select the scenarios that match each build. The default build checks the signup-disabled response from Auth. The browse-only build checks that guests can browse, provisioned members can sign in, and payment actions stay off.

With the synthetic HTTPS fixture origins and browse-only flags above, run the browse and launch tests using a simulated Vercel ingress:

```sh
export COLLECTVAULT_RECRUITER_BROWSE=1 COLLECTVAULT_RECRUITER_DEMO=1
export VERCEL=1
export COLLECTVAULT_BROWSE_EDGE_SECRET=synthetic_fixture_browse_edge_only_123
npx --yes pnpm@10.34.9 build
npx --yes pnpm@10.34.9 test:e2e tests/recruiter-browse.spec.ts tests/recruiter-launch.spec.ts
```

## Typed API client

The backend owns `backend/openapi.json`. From the project root, export the candidate schema:

```sh
(cd backend && uv run --locked python -m scripts.export_openapi)
```

From `frontend/`, regenerate the TypeScript schema and check the web call against it:

```sh
npx --yes pnpm@10.34.9 run generate:client
npx --yes pnpm@10.34.9 typecheck
```

`src/lib/api/` wraps the generated account, catalogue, vault and listing operations. In CI, run the backend export and then `npx --yes pnpm@10.34.9 run check:client` from `frontend/`. The pinned generator compares its output with the checked-in schema and fails when they differ. Run `typecheck` after that comparison. [Generator CLI](https://openapi-ts.dev/cli)

## Browser checks

With the local web server, Supabase and inbox running, install headless Chromium and run:

```sh
PLAYWRIGHT_SKIP_BROWSER_GC=1 npx --yes pnpm@10.34.9 exec playwright install chromium --only-shell
npx --yes pnpm@10.34.9 test:e2e
COLLECTVAULT_REAL_API=1 npx --yes pnpm@10.34.9 test:e2e
```

The default suite uses real local Supabase and mailbox delivery with a controlled account API response. Setting `COLLECTVAULT_REAL_API=1` also uses localhost FastAPI and PostgreSQL. Both runs create synthetic users in the disposable stack.

| Evidence | Observed result |
| --- | --- |
| Real local Supabase, FastAPI and PostgreSQL | Passed at 360 × 800 and 1440 × 900. Signup sent confirmation mail, unverified sign-in was denied, the link opened the account, reload kept the same ID, and the second verified identity received its own account. Sign-out and browser Back showed the guest prompt. |
| Controlled account API with real local Auth | Passed at both widths. Confirmed error recovery and request ID on 503, distinct messages for both 403 cases, token refresh and a retry on 401, and suppression of a delayed response after an identity switch. |
| Responsive layout and keyboard | At both widths, entry, credential forms, confirmation and account fit without horizontal scrolling. The email field showed focus, Tab reached password and submit, Enter submitted, and Enter on Sign out returned to sign-in. |
| Build and generated types | Frozen install, production build and typecheck passed. The client regenerated from the real backend export. The drift check accepted current output and rejected a deliberately stale copy. |

The backend handoff records credential validation and database access controls. This suite checks browser behavior through the account route.

## Phase 2 catalogue, prices and vault

From the entry or account page, open **Catalogue** and find a printing by name, set or collector number. The catalogue and printing pages fetch public data during server rendering. The price panel shows the selected condition, MYR, the date of each observation in UTC and its illustrative source. The pages use original CSS placeholders for card images.

Sign in to add a physical copy from a printing page. The vault loads the current member's copies and summary from FastAPI. Its totals, priced and unpriced counts and known-cost coverage come from the backend summary. An empty cost field records unknown cost, and entering 0 records a free copy. Edit or remove individual copies from the vault. After an uncertain save, select **Refresh vault**, review the recent copies, then select **Let me add another copy** if you intend to save a separate copy. A browser marker keeps Add blocked after reload or navigation for that member and printing. Its value is an opaque attempt ID. Notes, costs and access tokens are kept out of that marker.

Use the [backend Phase 2 setup](../backend/README.md#phase-2-catalogue-and-vault) to migrate the local database and import its demo catalogue. Keep the local API, web server, Supabase and mailbox running. From `frontend/`:

```sh
npx --yes pnpm@10.34.9 run generate:client
npx --yes pnpm@10.34.9 run check:client
npx --yes pnpm@10.34.9 typecheck
npx --yes pnpm@10.34.9 build
COLLECTVAULT_PHASE2=1 npx --yes pnpm@10.34.9 test:e2e tests/phase2.spec.ts
```

Use `dev` or start the new production build before running the browser check. Phase 2 is opt-in for the browser suite because it needs the hydrated local database. The real journey uses the imported catalogue and independently verified synthetic accounts. The recovery checks forward each create to the local API. One test drops the response, fails the first refresh and reloads, then verifies that a second POST waits for a successful refresh and deliberate review. The other reloads before the first response arrives and checks that the guard applies to the original member and printing. The fixed observations age out of the default 90-day chart and backend's 30-day valuation window.

### Phase 2 local results

All checks ran on the production build at 360 × 800 and 1440 × 900.

- **Real local API, Auth and PostgreSQL** — Both viewport runs passed server-rendered catalogue search by name, set and number, set filtering, cursor recovery, exact-printing details and priced and empty condition history. Both saved two separate copies, kept blank cost distinct from RM 0, edited and removed a copy, updated the backend totals, and kept the vault private after sign-out, Back and account switching.
- **Controlled lost response** — The extended test failed on the reviewed build at both widths. After the fix, both widths stayed blocked across reload after the failed refresh and while the POST reply was still pending. A fresh read and explicit review made a deliberate second copy possible. The guard stayed with the original member and printing.
- **Responsive and keyboard** — No horizontal overflow. Tests navigated and submitted with Tab and Enter. Typed keys selected the catalogue set, price condition and edited copy condition. The price history screenshots are under `test-results/` when the demo points are within the history window.
- **Phase 1 regression and build** — The real and controlled account checks passed at both widths. Frozen install, production build, typecheck and generated-client drift check passed against the actual backend export.

## Phase 3 marketplace and moderation

Open **Marketplace** from the header or select **Find listings for this printing** on a catalogue entry. Search by card name, set or collector number. Set, condition and exact printing filters combine, and the API supplies the sorted results. Public detail shows the seller's display name, availability, price and verified photos.

**Sell** opens private inventory. Create a draft from a catalogue printing, add a verified photo and publish. Active listings allow price and description edits or pausing. Drafts and paused listings also allow condition and photo changes. Load and review the latest listing when an edit conflicts. When a create reply is lost, refresh private inventory and deliberately choose whether to create another draft. When an upload reply is lost, refresh the photos and either retry the original file with the same upload ID or request removal. Only HTTP 204 confirms a discard. If the reply is lost or removal returns 404, the seller can retry removal after reloading. Another upload or publish stays blocked until the discard is confirmed. A timed upload or signing rejection shows the retry wait. Photo removal remains available from the loaded editor during that wait. The browser stores an attempt ID and, for uploads, a file hash scoped to the signed-in seller and listing. It stores no file, description or token in the recovery record.

A moderator can open **Moderate listings** from Account, enter a listing UUID, and hide an active or paused listing with an audit reason. If the hide reply is lost, refresh the listing to check the saved status before submitting another hide.

For local verification, use the [Phase 3 backend setup](../backend/README.md#phase-3-marketplace-and-listing-photos). It requires the migrated Phase 3 API, imported catalogue, local Auth and mail inbox, and a configured private Storage bucket. Start the new frontend production build on port 3000. Export the schema in `backend/`, then run from `frontend/`:

```sh
npx --yes pnpm@10.34.9 run generate:client
npx --yes pnpm@10.34.9 run check:client
npx --yes pnpm@10.34.9 typecheck
npx --yes pnpm@10.34.9 build
COLLECTVAULT_PHASE3=1 npx --yes pnpm@10.34.9 test:e2e tests/phase3.spec.ts
```

For all browser cases, run `python3 scripts/run-phase3-browser.py` from the project root with the web and API servers running. The launcher provisions a verified synthetic moderator for the run. For a direct Playwright run, set `COLLECTVAULT_PHASE3_MODERATOR_EMAIL` and `COLLECTVAULT_PHASE3_MODERATOR_PASSWORD` in the local test environment. The moderator case skips when either is absent. Playwright runs at 360 × 800 and 1440 × 900. The controlled held-listing case uses a managed API fixture. The recovery cases inject interrupted requests or responses at the browser boundary and use FastAPI and Storage for the writes that reach the server. Tests create synthetic accounts, listings and photos in the disposable local stack.

The discard regression sends a delayed upload after a confirmed discard and checks that the real API rejects the old ID. To exercise frontend recovery before the corrected API is installed, run this from the project root:

```sh
PHASE3_CONTROL_DISCARD=1 python3 scripts/run-phase3-browser.py --grep 'unacknowledged discard|429 preserves|moderators recover'
```

This mode supplies the discard acknowledgements at the browser boundary. The throttle cases always inject `429` and `Retry-After` at that boundary. The moderator test forwards the hide to the local API, drops the reply, then checks the saved state with a fresh read.

## Phase 4 checkout and order status

A signed-in buyer opens an available listing and selects **Buy this card**. A guest gets **Sign in to buy** and returns to the same listing. The seller sees **Your listing** and no buy action. A reserved listing shows as unavailable. The buy area checks ownership with the seller-only listing read; the API's self-purchase refusal still applies if that check fails.

`/checkout/[listingId]` shows the exact card, subtotal, simulated shipping, tax, total and currency from `GET /listings/{id}/quote`, then a Malaysian address form labelled as a demo that needs made-up details. **Reserve** sends `POST /checkout` with a new UUID v4 `Idempotency-Key`. Before sending, the browser keeps the key, body and confirmed quote in this tab's session storage under the member and listing. A lost reply, timeout, 5xx, 503 paused checkout, 401 or 429 keeps that record, and **Retry reservation** resends the same key and body after any `Retry-After` wait. A success or a definitive rejection removes it, so the next attempt gets a new key. While the outcome is unknown the record stays, and **Check your orders** links to `/orders`, which lists the order if it was made (Phase 5). `QUOTE_CHANGED` loads a fresh quote and keeps **Reserve** disabled until the buyer accepts the new total. `LISTING_UNAVAILABLE`, `SELF_PURCHASE`, `IDEMPOTENCY_KEY_REUSED` and 404 each show a recovery path. Signing out or switching accounts removes other members' records.

`/orders/[id]` reads `GET /orders/{id}` and `GET /orders/{id}/checkout`. It polls after 2 s, backs off by 1.5× to 10 s, resets to 2 s when the state changes, pauses while the tab is hidden and offers **Refresh status** after one minute. It stops polling once the order is closed. **Pay with Stripe (test mode)** appears only in the ready state. On selection the page reads the checkout status again and opens only an `https://checkout.stripe.com` URL. The page never renders, logs or stores the URL and keeps only whether one exists. A Stripe return lands here; the page removes its query string and shows only the backend status. **Cancel order** handles 202, 200 and 409. Closed orders show the confirmed time or the cancellation reason. The seller editor stays read-only during a hold and explains it.

`src/lib/api/checkout.ts` uses the shared generated client and schema types from `backend/openapi.json`. After a backend contract change, run `generate:client`, then `check:client`, `typecheck` and `build`.

### Phase 4 browser checks

Build first; both suites use the current production build.

```sh
npx --yes pnpm@10.34.9 build
COLLECTVAULT_PHASE4=1 npx --yes pnpm@10.34.9 test:e2e tests/phase4.spec.ts
```

The controlled suite starts its own `next start` on `127.0.0.1:3104` and a listing stub on `127.0.0.1:8104`. A test-only preload (`tests/support/phase4-ssr-preload.cjs`) sends that server's listing reads to the stub. The browser's FastAPI, Supabase Auth and Stripe requests are answered inside the test (`tests/support/phase4.ts`), and any request outside that contract fails the test. Stripe is replaced by a local stand-in page. It writes nothing to local Auth, PostgreSQL or Storage and leaves ports 3000 and 8000 alone. Override the ports with `COLLECTVAULT_PHASE4_WEB_PORT` and `COLLECTVAULT_PHASE4_STUB_PORT`.

With the new build on port 3000, the Phase 4 API and checkout worker on port 8000, local Auth, inbox and Storage:

```sh
COLLECTVAULT_PHASE4_REAL=1 npx --yes pnpm@10.34.9 test:e2e tests/phase4-real.spec.ts
```

The real suite creates synthetic sellers, buyers, listings, photos and orders, and cancels each order it reserves. It never selects **Pay**.

## Phase 5 order history, sales and shipping

The header links **Orders** (`/orders`) and **Sales** (`/seller/orders`) on narrow and wide layouts. Account also links both.

- `/orders` lists the buyer's purchases from `GET /orders`, newest first, with **Load older orders** for the next cursor page. Each row shows the card, total, order state in words (pending payment, confirmed, or cancelled with its reason) and shipment state, and opens `/orders/[id]`. A pending order has **Resume checkout**. The list shows no address. If this tab holds a reservation request whose reply was lost, a notice links back to that checkout.
- `/seller/orders` lists the seller's confirmed sales from `GET /seller/orders`, with **Load older sales**. `/seller/orders/[id]` reads `GET /orders/{id}` and shows the sale with its made-up delivery details. **Mark as shipped** sends `POST /orders/{id}/ship` once, with an optional demo tracking reference. The reference is trimmed, must be 1 to 80 characters and contain no control characters, and is omitted when empty.
  - After a lost reply, timeout, 5xx, 503 or 429, the field is locked to the sent value and **Send again with the same reference** repeats it, after any `Retry-After` wait.
  - A 409 reloads the order and shows the saved shipment.
  - A 422 marks the field.
  - Once shipped, the form is replaced by the shipment and its reference.
- `/orders/[id]` shows the buyer the shipment state, shipped time and tracking reference.
  - The seller of a confirmed order who opens this page is taken to `/seller/orders/[id]`. The buyer-only status read refuses them; the order read does not.
  - A buyer who opens `/seller/orders/[id]` for their own order is taken back to `/orders/[id]`.
- After **Pay with Stripe**, the tab keeps a 45-minute marker, without the link, under the member and order. Back on the order page while the order is still pending and ready, the page reads **Checking your payment**, tells the buyer not to pay again, and offers only a secondary **Return to the payment page**. The backend status remains the only source of a paid state; neither the marker nor a return parameter sets one. The marker clears when the order closes, on sign-out and on an account switch.
- Lists and sale views are private queries keyed by member. Sign-out and account switching remove them.

- On `/account`, **Save name** sends the display name through `PATCH /me`. The form shows validation errors next to the input and confirms the name returned by the API. Buyers see the saved name on the seller’s listings.

The order and account routes use the shared generated client. After changing the backend export, run `generate:client`, `check:client`, `typecheck` and `build`.

### Phase 5 browser checks

```sh
npx --yes pnpm@10.34.9 build
COLLECTVAULT_PHASE5=1 npx --yes pnpm@10.34.9 test:e2e tests/phase5.spec.ts
```

The controlled suite starts its own `next start` on `127.0.0.1:3105`, with a catalogue and listing stub on `127.0.0.1:8105`. It reuses the Phase 4 server-side preload. The browser's FastAPI, Supabase Auth and Stripe requests are answered inside the test (`tests/support/phase5.ts`), and any request outside that contract fails the test. The suite writes nothing to local Auth, PostgreSQL or Storage. It covers:

- every order state and paging, resume, and the seller list and detail
- shipping, including same-reference replay after a lost reply, 409 on a different reference, and reference validation
- non-party, unpaid-seller and guest access
- display-name save, reload, validation errors, and account switching
- findings N3, N4 and N5
- keyboard use with visible focus and text labels
- 429 with `Retry-After` on the marketplace and listing pages
- no horizontal scrolling on each page at 360 and 1440 px

The CV-10 test saves full-page captures to `COLLECTVAULT_PHASE5_CAPTURES`, or to `test-results/` when it is unset. Before each capture it covers every `[data-delivery-details]` block in place, then fails if any made-up address text or field value is still visible. Override the ports with `COLLECTVAULT_PHASE5_WEB_PORT` and `COLLECTVAULT_PHASE5_STUB_PORT`.

With the new build on port 3000, the Phase 5 API and checkout worker on port 8000, local Auth, inbox and Storage:

```sh
COLLECTVAULT_PHASE5_REAL=1 PLAYWRIGHT_NO_COPY_PROMPT=1 \
  node --env-file=.local/phase5-real.env node_modules/@playwright/test/cli.js test tests/phase5-real.spec.ts
```

The real suite creates synthetic accounts, listings and orders. It cancels each order it reserves and pauses each listing it publishes, including after a failure. The ship case uses the local seller and buyer logins from the ignored `.local/phase5-real.env` file. Set `COLLECTVAULT_PHASE5_ORDER_IDS` to eight comma-separated confirmed orders for those accounts. Each browser width ships one order. The default uses the first pair. Set `COLLECTVAULT_PHASE5_SHIP_PAIR` to `1` or `2` to use the next unused pair on a repeat run. Keep the final pair unshipped for read-only checks.

The CV-10 test captures eight pages per viewport from the real API and logs their document and viewport widths. Set `COLLECTVAULT_PHASE5_CAPTURES` for the output folder. The test opens the already-confirmed order at the checkout return destination.
