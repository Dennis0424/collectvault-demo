# CollectVault product requirements

**Target** — Web MVP for a controlled sandbox demo

## Source and scope

| Basis | What it supports |
| --- | --- |
| Recruiter screenshot | The role concerns a collectibles product and mentions TCG, sneakers and other collectibles. The role is remote, emphasizes mobile and includes web. The post also gives hiring criteria, one opening and an RM 20,000 recruiting budget figure whose period is unspecified. |
| User direction in the design chat | Build the web experience first and make it responsive. Use Next.js, TypeScript, FastAPI, SQLAlchemy, PostgreSQL, Supabase Auth and Storage, and Stripe sandbox. Start with Pokémon TCG and leave room for AI and native mobile. |
| CollectVault product proposal | Catalogue, private vault, indicative pricing, seller listings, fixed-price marketplace, sandbox checkout, order history and minimal moderation. The screenshot provides no feature list, data model, commercial rules or technology requirements. |

Source for recruitment context and project direction. [System Design Web App](chatgpt-conversation://6b10a5e0-1fc4-83ec-872a-56f8438e6292)

## Product and users

Collectors can find the exact printing they own or want, keep a private inventory, and see comparable listings. Sellers can publish a photograph of the specific card, quote a fixed price and simulate fulfilling a confirmed order. The same verified account can collect, buy and sell. A staff account has an explicitly assigned moderator permission.

| User | Jobs |
| --- | --- |
| Visitor | Search the catalogue, identify a printing and browse available listings. |
| Collector | Log, edit or remove a physical copy and see which copies have reference prices. |
| Buyer | Review terms, reserve a single listing, pay in the sandbox and track the resulting order. |
| Seller | Create and publish a listing, change price or pause available inventory, and view and fulfil confirmed orders. |
| Moderator | Hide a listing with a reason and review the resulting audit record through operator tooling. |

## Working assumptions

| ID | MVP decision | Rationale and revisit point |
| --- | --- | --- |
| A1 | Malaysia demo, MYR, English UI, English-language ungraded Pokémon singles. The system distinguishes set, collector number and printing. | A focused launch fixture. Revisit category, region and language when validating audience. |
| A2 | One physical unit per listing, one listing per order, fixed price. Each vault row represents one physical copy. The vault and listings are independent. | The seller selects a variant from the catalogue when listing. Linking a vault copy to a listing and automatically transferring ownership require a later product decision. |
| A3 | Email/password via Supabase with email verification for member actions. Verified members can sell, buy from other accounts and manage a private vault. | Demo accounts can be invited. Real seller eligibility and verification require separate decisions. |
| A4 | Stripe-hosted Checkout, MYR test cards, flat RM 8 simulated shipping, tax RM 0 and no platform fee. A synthetic MY destination is entered in CollectVault. | Establishes a repeatable demo contract. The seller marks an order shipped with an optional *demo* tracking reference. |
| A5 | Start with a repeatable, curated catalogue fixture, rights-cleared art or placeholders, and seeded illustrative price points. | Confirm image and data permissions and provider terms before public distribution or licensed feed integration. No external price subscription is assumed. |
| A6 | An open Stripe session expires around 45 minutes after reservation creation. Uncertain payment attempts can hold inventory longer while the worker reconciles. | Preserves inventory correctness. Abandonment policy and timing can be revisited after sandbox tests and user feedback. |
| A7 | The deliverable targets a controlled demo with one application region. Real orders, money, shipping and personal addresses are outside that environment. | A live launch needs a separate approval and plan covering merchant model, Stripe Connect and seller onboarding, tax, privacy, refunds, chargebacks and fulfilment support. |

## MVP requirements and acceptance

| ID | Requirement | Acceptance |
| --- | --- | --- |
| CV-01 | Public catalogue and marketplace | A visitor finds an imported printing by card name, set or collector number. Set and condition filters work on marketplace results. Printing detail separates set, number, finish and available listings. Invalid filters provide a recovery path. Hidden or sold listings disappear from the public marketplace. |
| CV-02 | Accounts and privacy | A verified account can open its vault and role-appropriate orders on desktop and mobile. Guests are prompted to sign in. Accounts cannot read each other’s vault data, edit listings or mutate orders outside their permitted role. |
| CV-03 | Private vault | A collector can add two physical copies of the same printing, edit condition, cost or note and delete a copy without affecting listings. Unknown cost is distinct from RM 0. Summary shows the total of priced copies and the number of unpriced copies. |
| CV-04 | Reference pricing | A variant displays separate condition-specific reference points with source, date and demo label. Current vault estimates use only matching variant, condition and currency. A missing or stale current reference leaves the copy unpriced. Asking prices remain separately labelled. |
| CV-05 | Seller inventory and photos | A seller uploads at least one verified image to publish and can pause or edit an unreserved listing. A stale edit produces a conflict. Reserved listings cannot be changed by the seller. Public responses include seller display name and processed photos, while private details stay protected. |
| CV-06 | Quote and reserve | Review shows the exact item, shipping, total and currency. Two buyers competing for one listing produce one hold and one conflict. A changed quote requires explicit review. Retrying a committed checkout request with the same key and body returns the original order. |
| CV-07 | Sandbox checkout and recovery | Stripe success confirms one order and sells one listing. A browser return alone leaves payment pending. Duplicate or delayed events are harmless. A cancelled or expired attempt releases stock only after verified non-payment or proof that no session creation started. A decline permits retry on the same open session. Ambiguity remains pending and is visible to the operator. |
| CV-08 | Orders and fulfilment | A buyer sees pending, confirmed and cancelled purchases. A seller sees confirmed sales and may mark an unshipped sale shipped once. Buyers can see the resulting shipment state. An order retains the original price, card identification and fulfilment details after subsequent catalogue or listing changes. |
| CV-09 | Moderation | A moderator can hide an active or paused listing and record a reason. A pending order enters cancellation processing, with stock held until payment is reconciled. If payment already succeeded, the confirmed order remains visible to its parties while the listing stays out of public results. |
| CV-10 | Responsive and accessible UI | At 360 px and 1440 px, catalogue, vault, listing, checkout return and orders fit without horizontal scrolling. Key flows work with keyboard navigation, visible focus and text labels. Forms provide actionable field errors and the checkout return gives a readable pending state. |

## Reference pricing and vault valuation

Use fixture points indexed by variant, condition and UTC observation date. A current reference is the latest demo point at or before now, at most 30 days old. The dated chart can still include older points. The vault summary adds current estimates for priced copies and reports coverage. Sum known acquisition costs separately and show their coverage. Display an empty estimate when no copies are priced. Defer portfolio history and gain percentage until acquisition and reference data support a clear comparison.

## Web surfaces

| Route | Purpose |
| --- | --- |
| `/`, `/catalog`, `/catalog/variants/[id]` | Entry, catalogue search and exact-printing details |
| `/marketplace`, `/listings/[id]` | Browse seller inventory and review one card |
| `/sign-in`, `/sign-up`, `/auth/callback` | Account and verification |
| `/vault` | Private holdings, cost and estimate coverage |
| `/seller/listings`, `/seller/listings/[id]` | Create and manage seller inventory |
| `/checkout/[listingId]`, `/orders/[id]`, `/orders` | Review, sandbox return and purchase history |
| `/seller/orders`, `/seller/orders/[id]` | Confirmed sales and simulated fulfilment |
| `/admin/listings/[id]` | Moderator view and hide action by listing ID |

## Release measures and later scope

Release the controlled demo when all CV criteria pass. Record fixture version, narrow and wide screenshots, two-account concurrency results, the sandbox success and cancellation paths and reconciliation drill evidence. In demo telemetry count starts, confirmed orders, release reasons, checkout conflicts and the age of unresolved holds. Establish performance and conversion baselines from demo traffic before setting business targets.

P1 candidates include watchlists, negotiated offers, linking a vault copy to a listing, licensed price feeds, graded and other-language cards, and richer seller tools. P2 candidates include AI photo identification with user confirmation, React Native with Expo, other categories, messaging, trading and real commerce. Turn each candidate into a separate requirement before implementation.
