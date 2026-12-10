# CollectVault workflows and state transitions

## Discover a printing and track a copy

1. A visitor enters a card name, set name or collector number and opens the matching variant. The page shows the exact printing, condition-specific reference points and a link to available marketplace listings for the variant.
2. A member adds one physical copy to the vault with condition, optional acquisition cost and optional private note. The API writes the row under the resolved owner. Repeat the action for a distinct copy.
3. Fetch holdings and summary after mutations. Apply the 30-day reference policy in [PRD.md](PRD.md). Missing reference points produce a coverage gap. Render the chart with source, condition and date, including an accessible text summary.

## Publish and maintain a listing

1. Select a catalogue variant, enter a condition, price and optional description. FastAPI validates the fields and saves a draft.
2. Submit the image to FastAPI with a client-generated upload UUID. Validate limits and decode the file. Under the listing lock claim its next free photo slot and persist the pending row, immutable key, body hash and a short upload lease before calling Storage. Put the normalized JPEG at that key with overwrite disabled. On retry after a lease expires, require the same upload ID and body hash. If the object exists, verify that its bytes match the expected normalized hash for that upload. Persist the expected normalized hash before uploading. If the object is absent and a retry after a deploy produces a different normalized hash, reject that retry. The seller can remove the pending image and start a fresh upload.
3. Reacquire the listing lock. Promote to ready only if the same pending upload is still eligible and the image lease still belongs to this attempt. Increase listing version for a newly ready image. The worker tombstones abandoned pending rows after 15 minutes and retries deletion of objects from removed or abandoned rows. The handler uses bounded timeouts. Retain tombstones and repeat cleanup to catch a late Storage write. An upload retry that finds a ready row returns a fresh signed read URL. Removed rows can never be promoted or reused.
4. Read the latest listing version and publish. Require one to four ready photos, no pending uploads and no hold. This moves draft or paused to active. The public list includes active listings without a hold. An active listing with a hold can show a reserved detail page.
5. A seller can pause an active listing with no hold, or update its price or description. In draft or paused status they can also update condition or change photos. The version check preserves edits made in another tab. Sold and moderated listings are read-only for the seller.

## Quote, reserve and pay

```mermaid
sequenceDiagram
    participant B as Buyer web
    participant A as FastAPI
    participant D as PostgreSQL
    participant W as Checkout worker
    participant S as Stripe sandbox
    B->>A: GET listing quote
    A-->>B: Item, listing version and totals
    B->>A: POST checkout with idempotency key
    A->>D: Lock listing, snapshot order, hold unit and queue job
    D-->>A: Commit
    A-->>B: 202 order ID
    W->>D: Lease job and record creation started
    W->>S: Create one card-only Checkout Session
    W->>D: Bind verified session to attempt
    B->>A: GET order checkout state
    A-->>B: Ready with hosted URL
    B->>S: Pay with a test card
    S-->>B: Redirect to order page
    S->>A: Signed webhook
    A->>D: Deduplicate event and wake job
    W->>S: Retrieve Session and PaymentIntent
    W->>D: Confirm order, consume hold, sell listing in one commit
    B->>A: Read order
    A-->>B: Confirmed, unshipped
```

The worker can reach the same outcome by polling if the webhook is delayed or unavailable.

| Step | Contract and recovery |
| --- | --- |
| Quote | FastAPI returns current version, exact card identity and an amount breakdown computed from stored price, 800 sen demo shipping and zero tax. The browser shows the item, totals and synthetic destination before submission. |
| Reserve | Validate ownership, state and price after locking. Repeat a timed-out API submission with the same client key and canonical body. Two callers with distinct valid requests cannot both reserve one unit. A winning reservation hides the listing from browse and creates one pending order. |
| Create | At reservation time set `create_until = t0 + 10 min` and the absolute Stripe `expires_at = t0 + 45 min`, rounded to whole seconds for Stripe and stored as the same UTC timestamp. Record immutable Stripe request parameters and a deterministic key derived from attempt UUID before making the first call. Start provider operations only after the worker knows the initiation marker committed. If commit acknowledgement is lost, verify the durable row first. Use one-time hosted Checkout, MYR, `card` only, automatic capture, recovery disabled, fixed prices, no discounts, no automatic tax, no adaptive pricing and no Stripe shipping address collection. Include the item subtotal and simulated shipping in the charged line items. Add order ID as `client_reference_id` and order and attempt IDs to Session metadata. Use allowlisted web return URLs. A request near the create cutoff still has about 35 minutes until the stored expiry, leaving margin over Stripe's 30-minute minimum. Bound network deadlines and forbid create retries at or beyond the cutoff, including SDK automatic retries. [Stripe Checkout Session creation](https://docs.stripe.com/api/checkout/sessions/create) · [Stripe idempotent requests](https://docs.stripe.com/api/idempotent_requests) |
| Bind or recover | A verified open session can be bound from creation output or from a Stripe API retrieval prompted by a known signed event. A transport timeout leaves the attempt in `creating`. Keep the same Stripe key and parameters on bounded retries. A cancellation requested while creation is uncertain suppresses the URL. Inside the create window the worker may retry the same create operation to discover the result, then expire any open session. A committed `unstarted` attempt may close on request or after its cutoff without calling Stripe. |
| Take payment | Redirect only through the buyer-only status endpoint and a buyer action. Declines or cancelled 3DS can leave the same session open for another try. On browser return show the backend status, with a link to resume or request cancellation as appropriate. Cancel/back redirects do not cancel an order. |
| Reconcile | Verify webhooks before acknowledging. Accept `checkout.session.completed` and `checkout.session.expired` as wake signals. Route by attempt and order metadata. Ignore unrelated objects. Retain a verified application event with unresolved correlation in the inbox and flag it for operator follow-up. The worker checks the session independently via Stripe using the sandbox key. Poll healthy open sessions about every 30 seconds, and wake promptly for cancellation, deadline or a relevant webhook. An event sent before session binding can supply a candidate session ID via the inbox. Compare candidate and established binding and flag conflicting verified sessions. |

## State and authoritative evidence

| Current state | Evidence or action | Result |
| --- | --- | --- |
| Active, available listing | Commit a successful reserve | Listing remains active with a held reservation, order `pending_payment`, attempt `unstarted`; public browse excludes the row. |
| Pending, attempt `unstarted` | Cancellation or create cutoff, and the aggregate lock proves no initiation marker exists | Order `cancelled`, attempt `closed_unpaid`, reservation `released`. |
| Pending, attempt `creating` | Matching Stripe session retrieved as open | Attempt `open`. The buyer may pay if no cancellation or review is in effect. |
| Pending, session is known | Verified Session `complete` and `paid`, with a linked sandbox PaymentIntent `succeeded` whose received amount and currency match | Order `confirmed`, attempt `captured`, hold `consumed`, listing `sold`. A cancellation request may remain in the history. |
| Pending, session is known | Verified Session `expired` and `unpaid`, with no PaymentIntent or a linked sandbox PaymentIntent `canceled` with zero amount received | Order `cancelled`, attempt `closed_unpaid`, hold `released`. Listing retains its visibility state. |
| Pending, provider response uncertain | Timeout, create cutoff after a started attempt with no session, complete/unpaid more than two minutes past the expected expiry, unexpected intent state or identity/total mismatch | Keep the hold. Record review for unresolved or inconsistent evidence. A good verified observation can clear review and transition. |
| Terminal order | Duplicate or reordered signal | Retrieve the current state when useful. Apply an identical outcome as a no-op. No reopening, stock reassignment or compensating mutation from a contradictory event. Record an incident if authoritative provider data contradicts the terminal result. |

Validate Stripe API account and sandbox configuration, session identity, metadata, client reference, mode, `expires_at`, amount and currency against the frozen attempt before adopting a session. Verify the PaymentIntent relationship and provider evidence used by the transition. An open observation can never regress a terminal row. Terminal evidence is committed with all related rows locked as specified in [DATABASE.md](DATABASE.md). [Stripe Checkout Session fields and status](https://docs.stripe.com/api/checkout/sessions/object) · [Stripe webhook delivery semantics](https://docs.stripe.com/webhooks)

## Cancellation, expiry and moderation races

- **Buyer request.** Buyer-only cancel sets the first request timestamp and reason `buyer_cancelled` and wakes the job. This action hides the hosted URL in the API. An already issued URL can remain usable until Stripe closes it. If the known session is still open, ask Stripe to expire it. Retrieve after the response, a timeout or a conflict. Apply terminal evidence under the aggregate locks. Payment wins when Stripe confirms it, including a payment made while cancellation was pending. [Stripe session expiry](https://docs.stripe.com/api/checkout/sessions/expire)
- **Deadline.** The database uses current UTC time after locking for cutoff decisions. The deadline requests verification and suppresses an elapsed checkout link. A held reservation remains held until a permitted terminal transition. A closed-unpaid order uses the first cancellation reason, otherwise `expired` for a closed Stripe session and `setup_timeout` for unstarted setup.
- **Moderation.** Lock the listing and check active or paused status. Set moderated and add the audit reason in the same transaction. An existing hold triggers cancellation with reason `moderated`, preserving any earlier request reason. A verified unpaid closure leaves the listing moderated. A verified payment can move the moderated listing to sold and retains the audit record. If payment committed before the hide action, the sold listing is already absent from public results and the hide call returns a state conflict.
- **Delay or outage.** If there is a known session, retry retrieval with a capped backoff. Put a known nonterminal or unverified payment into review after two minutes past its expected expiry, and continue safe reads. If creation started but its result is still unknown at the 10-minute cutoff, enter review and stop session creation. Wake it on a pertinent webhook or operator action. Only verified terminal evidence or a proven unstarted attempt can free stock.
- **Recovery runbook.** Alert with the identifiers and reason. In the correct Stripe sandbox, find the session using the stored identifiers, request logs or verified webhook data. Submit its ID through a restricted operator command that runs the same read-and-validate reconciliation code. Permit normal confirm or verified unpaid release only. When evidence stays absent or conflicting, leave the hold in review and retire the listing from the demo via moderation if still active. Use the audited reconciliation path for all changes to held stock and provider binding. Record the intervention and verify buyer and seller views.

## Order fulfilment

1. The buyer can see the order in every state. The assigned seller's view begins at confirmation. The API serves the immutable fulfilment snapshot to these participants on detail requests, and returns no address in lists.
2. The assigned seller marks a confirmed order shipped and can supply a demo tracking reference. Lock the aggregate, write `shipped_at` and optional reference once, and return detailed state. A duplicate matching request returns the same order. Competing different references conflict.
3. Display shipped state to both parties. The sandbox fulfils no physical shipment. Refunds, disputes, delivery proof, sales ledgers and payment transfers are work for later product phases.
