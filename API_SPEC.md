# CollectVault REST API v1

Base path `/api/v1`. FastAPI publishes OpenAPI in development and CI. Generate the TypeScript client from that schema. The public catalogue and marketplace accept anonymous GETs. The endpoint tables identify the public reads, the signed Stripe webhook and the member operations. Member routes require `Authorization: Bearer <supabase_access_token>` from the configured environment. Supabase Auth owns sign-up, verification, sign-in and refresh. The backend derives account identity and permissions from the token and app account data.

## Shared contract

- UUID identifiers, snake_case JSON keys, RFC 3339 UTC timestamps and ISO calendar dates. Every `*_minor` amount is an integer in MYR sen. A single listing price is 200–100,000,000 sen and acquisition cost is 0–100,000,000 sen when known.
- Schemas below use `?` for an optional property and `| null` for nullable. Response properties are present, including nullable ones. PATCH preserves omitted fields and accepts explicit null for clearable values. Reject unknown request keys, invalid UUIDs and clipped values. Trim presentation strings before validation.
- List endpoints return `{ "items": [...], "next_cursor": string | null }`. Requests accept `limit` (default 20, range 1–50) and `cursor`. Cursors are opaque, validated against the sort and filters, and scoped to the relevant caller. Use keyset comparison including ID as tie-breaker. Results may change between pages when inventory changes.
- Return `X-Request-ID` on every API response. Private responses, availability, quotes and any response with signed URLs use `Cache-Control: no-store`. Public schemas omit contact and order information.
- Shared condition codes are `NM, LP, MP, HP, DMG`. Listing states are `draft, active, paused, moderated, sold`. Order states are `pending_payment, confirmed, cancelled`. Shipment is `null` before confirmation, then `unshipped` or `shipped`.

## Public discovery and account

| Method and path | Access | Request | Success |
| --- | --- | --- | --- |
| `GET /catalog/sets` | Public | Cursor page | 200 page of `CardSet`, ordered by name then ID ascending |
| `GET /catalog/variants` | Public | Optional `q` (1–80 chars), `set_id`; cursor page | 200 page of `Variant`, by normalized card name then ID ascending |
| `GET /catalog/variants/{id}` | Public | Exact variant ID | 200 `Variant` |
| `GET /catalog/variants/{id}/prices` | Public | Required `condition`; optional `from` and `to` as a pair, inclusive span up to 366 calendar days. Default last 90 days including today. | 200 `PriceSeries`, oldest first |
| `GET /listings` | Public | Optional `q`, `set_id`, `variant_id`, `condition`, `sort=newest\|price_asc\|price_desc`; cursor page | 200 page of `Listing` for active unheld rows. Default newest by created time then ID descending. Price sorts tie by ID in the same direction. |
| `GET /listings/{id}` | Public | Listing ID | 200 `Listing` for active row, including reserved detail; 404 otherwise |
| `GET /me` | Member | — | 200 `Account`. Idempotently bootstraps a verified user. |
| `PATCH /me` | Member | `{display_name}` | 200 `Account` |

`q` is case insensitive. Match all name terms, a set-name substring or an exact normalized collector number. Combine filters with AND. Country, price and language filters are outside this first release.

| Schema | Fields |
| --- | --- |
| `CardSet` | `id, name, released_on: date \| null` |
| `Variant` | `id, card_name, set: CardSet, collector_number, language: "en", finish, rarity: string \| null, image_url: URL \| null` |
| `PriceSeries` | `variant_id, condition, currency: "MYR", points: [{amount_minor, observed_on: date, source: "demo_seed"}]`. Empty data returns an empty array. |
| `Listing` | `id, variant: Variant, seller_display_name, condition, price_minor, currency: "MYR", description: string \| null, version: integer, availability: "available" \| "reserved", photos: Photo[], created_at` |
| `Photo` | `upload_id, position: integer, url: URL`. URLs are signed for at most five minutes. |
| `Account` | `id, display_name, is_moderator: boolean`. Display name is 1–60 characters. |

## Vault and seller inventory

| Method and path | Access | Request | Success |
| --- | --- | --- | --- |
| `GET /vault/items` | Member | Cursor page | 200 page of own `VaultItem`, newest first by created time then ID descending |
| `POST /vault/items` | Member | `{variant_id, condition, acquisition_cost_minor?, note?}` | 201 `VaultItem`; each successful POST adds one copy |
| `PATCH /vault/items/{id}` | Owner | At least one of `condition, acquisition_cost_minor, note` | 200 `VaultItem` |
| `DELETE /vault/items/{id}` | Owner | — | 204 |
| `GET /vault/summary` | Member | — | 200 `VaultSummary` |
| `GET /seller/listings` | Member | Optional `status`, cursor page | 200 page of own `ManagedListing`, newest first by created time then ID descending |
| `GET /seller/listings/{id}` | Owner | — | 200 `ManagedListing` |
| `POST /seller/listings` | Member | `{variant_id, condition, price_minor, description?}` | 201 draft `ManagedListing` |
| `PATCH /seller/listings/{id}` | Owner | `{expected_version, condition?, price_minor?, description?}`; at least one edit | 200 `ManagedListing` |
| `PUT /seller/listings/{id}/images/{upload_id}` | Owner | Multipart `file` | 201 `Photo` for a new upload, 200 for a matching ready replay |
| `DELETE /seller/listings/{id}/images/{upload_id}` | Owner | — | 204 once the upload ID is permanently discarded on this listing. An owner can discard an unseen ID on an editable listing. Repeating a successful discard returns 204. |
| `POST /seller/listings/{id}/publish` | Owner | `{expected_version}` | 200 `ManagedListing` with status active |
| `POST /seller/listings/{id}/pause` | Owner | `{expected_version}` | 200 `ManagedListing` with status paused |
| `GET /admin/listings/{id}` | Moderator | — | 200 `ManagedListing` |
| `POST /admin/listings/{id}/hide` | Moderator | `{reason}`, 1–500 chars | 200 `ManagedListing`; repeat on moderated listing yields existing result |

`VaultItem` is `{id, variant: Variant, condition, acquisition_cost_minor: integer | null, note: string | null, created_at}`. Cost and note default to null. Note is at most 500 characters. Variant remains fixed for the row. For an ambiguous vault or listing create response, refresh the corresponding list before opting to repeat the creation. `VaultSummary` is `{currency: "MYR", total_items, priced_items, unpriced_items, estimated_value_minor: integer | null, known_cost_items, known_cost_minor: integer | null, as_of: timestamp}`. Sum one price per eligible copy. Return null for an empty priced or known-cost subset. Display coverage with both totals.

`ManagedListing` uses the `Listing` fields with `availability: "available" | "reserved" | "unavailable"`, adding `seller_id` and `status`. Report `reserved` for an existing hold even when moderated and `unavailable` for other non-active listings. Description is nullable with a 1,000-character limit. Version changes when availability, content, visibility or ready photos change. A seller can edit all editable fields in draft or paused status and only price or description in active status. Seller writes require no hold. Photos can change in draft or paused status. Publish requires one to four ready photos and zero pending uploads. Pause requires active status. A hide action requires active or paused status. Check existing holds and `expected_version` under the listing lock.

The client generates a UUID once per upload. A reused ID with different bytes returns `409 UPLOAD_ID_REUSED` and a concurrent matching upload returns `409 UPLOAD_IN_PROGRESS` until it is ready. A removed upload ID cannot be reused. Files are limited to JPEG, PNG or WebP, 5 MiB and 16 megapixels. Photos use the next free numbered position. Refetch the listing after photo mutation.

Keep an uncertain upload's recovery record until a fresh read finds the verified photo or the server acknowledges discard. A missing photo in a fresh read or a 404 from removal leaves the outcome unresolved. Acknowledged discard prevents a delayed request from restoring that upload ID.

The API limits retained photos and new upload claims per seller. It also limits the number of photo URLs signed per time window. On a timed rejection, follow `Retry-After` before retrying the same operation. See the [local demo limits](backend/README.md#phase-3-marketplace-and-listing-photos).

## Checkout, orders and payment notifications

| Method and path | Access | Request | Success |
| --- | --- | --- | --- |
| `GET /listings/{id}/quote` | Member | — | 200 `Quote` for currently purchasable item |
| `POST /checkout` | Member | `Idempotency-Key` header (UUID v4) and `ReserveRequest` | 202 new reservation or 200 matching replay, both current `OrderSummary` with `Location: /api/v1/orders/{id}` |
| `GET /orders` | Member | Cursor page | 200 page of own purchase `OrderSummary` objects, created time then ID descending |
| `GET /seller/orders` | Member | Cursor page | 200 page of own confirmed sale `OrderSummary` objects, created time then ID descending |
| `GET /orders/{id}` | Buyer or confirmed order's seller | — | 200 `OrderDetail` |
| `GET /orders/{id}/checkout` | Buyer | — | 200 `CheckoutView`; repeatable status read |
| `POST /orders/{id}/cancel` | Buyer | No body | 202 `OrderDetail` with cancellation requested while pending, 200 `OrderDetail` if already cancelled, 409 if confirmed |
| `POST /orders/{id}/ship` | Assigned seller | `{tracking_reference?}` | Send `{}` to omit tracking. A supplied reference is trimmed and must contain 1–80 characters with no control characters. An explicit null returns 422. Success returns 200 `OrderDetail`. Replaying the same normalized reference returns the current detail. Changing it after shipment returns 409 `INVALID_STATE`. |
| `POST /webhooks/stripe` | Stripe signature | Exact raw request body and `Stripe-Signature` header | 204 after verified receipt and durable write, verified duplicate or ignored type. 400 invalid signature, malformed envelope or live-mode payload. 503 if a required write fails. |

| Schema | Fields |
| --- | --- |
| `Totals` | `currency: "MYR", subtotal_minor, shipping_minor, tax_minor, total_minor`. Tax is zero and shipping is 800 sen. |
| `ItemSnapshot` | `variant_id, set_name, card_name, collector_number, language: "en", finish, condition` |
| `Quote` | `listing_id, listing_version, item: ItemSnapshot, totals: Totals` |
| `ShippingAddress` | `recipient_name` (1–80), `line1` (1–120), `line2?: string \| null` (1–120 when present), `city` (1–80), `state` (1–80), `postal_code` (exactly five digits as text), `country: "MY"`. Responses include `line2` as null when absent. Use synthetic values in this demo. |
| `ReserveRequest` | `listing_id, expected_listing_version, expected_total_minor, shipping_address: ShippingAddress` |
| `OrderSummary` | `id, listing_id, status, item: ItemSnapshot, totals: Totals, fulfilment_status: null \| "unshipped" \| "shipped", closed_reason: null \| "buyer_cancelled" \| "moderated" \| "expired" \| "setup_timeout", created_at` |
| `OrderDetail` | All `OrderSummary` fields plus `shipping_address: ShippingAddress, confirmed_at: timestamp \| null, shipped_at: timestamp \| null, tracking_reference: string \| null, cancel_requested: boolean`. The optional tracking field is 1–80 characters when non-null. |
| `CheckoutView` | `order_id, order_status, state: "preparing" \| "ready" \| "closing" \| "review" \| "closed", checkout_url: URL \| null, expires_at: timestamp \| null` |

The client confirms a quote by sending its version and total. The server calculates the amount and validates the item again while locked. A known self-purchase is forbidden. A reserved or sold listing conflicts. A hidden, draft or paused listing is unavailable to public checkout and returns 404 unless an authorized buyer is replaying an existing purchase by idempotency key. For an otherwise purchasable listing, a version or total mismatch requires a fresh quote. No buyer-supplied price is used for payment.

Scope the idempotency key to buyer and checkout operation. Hash canonical validated body values, including normalized address and the expected quote. A successful replay is resolved before checking current listing state and returns the same order ID and current status. A different normalized body under the same committed key yields `409 IDEMPOTENCY_KEY_REUSED`. Rejected transactions create no key or order. Resolve matching committed replays even when the checkout initiation flag is paused. If the network result is unknown, retry the same request with the same key. Use a new key for a new or revised checkout after a definitive rejection or closure.

`CheckoutView` emits `closed` on any terminal order. Otherwise the precedence is `review`, then `closing` (cancellation requested or the bound session deadline reached), then `ready` (known open session, URL present and deadline still in the future), then `preparing`. Return a URL only for `ready`. Expose `expires_at` when a session is bound and the order is still pending. Clients show explicit progress and resume a pending order from history. Poll every two seconds initially, back off up to ten seconds, pause when hidden and offer a manual refresh after one minute. Launch Stripe only on an explicit buyer action. Both Stripe return URLs target `/orders/{id}`; a return or URL parameter never sets paid state.

### Example reserve request

```http
POST /api/v1/checkout
Authorization: Bearer <supabase_access_token>
Idempotency-Key: cfe17972-43d9-42c2-a988-0f29f7bbd47b
Content-Type: application/json
```

```json
{
  "listing_id": "8066ab9c-bb3e-4b25-826f-ef8c475ff4cd",
  "expected_listing_version": 4,
  "expected_total_minor": 85800,
  "shipping_address": {
    "recipient_name": "Demo Buyer",
    "line1": "01 Demo Street",
    "city": "Demo City",
    "state": "Selangor",
    "postal_code": "40000",
    "country": "MY"
  }
}
```

An RM 850.00 subtotal plus RM 8.00 shipping gives a total of RM 858.00. On 202, read the order ID in the response and use the buyer-only checkout status endpoint to get the hosted URL.

## Errors

JSON error envelope for application errors. Map FastAPI request validation to this shape. `details` is an object and defaults to `{}`. For validation use a `fields` array with `path` and `message` for each error. No raw provider messages, stack traces or personal information appear in the response.

```json
{
  "error": {
    "code": "QUOTE_CHANGED",
    "message": "Review the updated quote before paying.",
    "details": {},
    "request_id": "63a32660-3b36-4ef4-8d9f-7777f67f2ac5"
  }
}
```

| HTTP | Codes and client action |
| --- | --- |
| 400 | `INVALID_CURSOR` restart pagination. `INVALID_WEBHOOK` records a signature/envelope failure. |
| 401 | `UNAUTHENTICATED` refresh the session or sign in. |
| 403 | `EMAIL_UNVERIFIED`, `ACCOUNT_DISABLED`, `FORBIDDEN`, `SELF_PURCHASE`. Explain the permitted action. |
| 404 | `NOT_FOUND`. Also mask another user's private object. |
| 409 | `QUOTE_CHANGED` fetch a quote and reconfirm. `LISTING_UNAVAILABLE` refresh results. `VERSION_CONFLICT` refresh seller editor. `INVALID_STATE` refresh listing or order. `IDEMPOTENCY_KEY_REUSED` resolve the original request. `UPLOAD_ID_REUSED` generate a fresh ID for a new image. `UPLOAD_IN_PROGRESS` retry the same upload. |
| 413 | `PAYLOAD_TOO_LARGE`. Choose a smaller file. |
| 415 | `UNSUPPORTED_MEDIA_TYPE`. Choose an accepted file type. |
| 422 | `VALIDATION_FAILED`. Correct the indicated fields. |
| 429 | `RATE_LIMITED` with `Retry-After`. Wait and retry. |
| 500/503 | `INTERNAL_ERROR` or `SERVICE_UNAVAILABLE` (including paused checkout initiation). Use the request ID for support. For an ambiguous checkout write, retry the original key and payload. |

Before implementing a new response shape or transition, update the corresponding section in [DATABASE.md](DATABASE.md) or [WORKFLOWS.md](WORKFLOWS.md).
