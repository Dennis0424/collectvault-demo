# CollectVault v1.0 design documentation

**Status** — Proposed build specification · Web MVP · 3 December 2026

CollectVault is a responsive Pokémon TCG catalogue, private collection tracker and fixed-price sandbox marketplace. A visitor can find an exact printing, a collector can record a copy in their vault, and two demo accounts can complete a purchase through Stripe Checkout. Next.js runs the web experience and FastAPI owns the rules and data. Native mobile and AI recognition are later phases.

## Try the local fulfilment demo

Sign in as `demo-buyer@example.com` and open [Purchases](http://127.0.0.1:3000/orders) to read a shipment or resume a pending checkout. Sign in as `demo-seller@example.com`, open [Sales](http://127.0.0.1:3000/seller/orders), choose a confirmed order and mark it shipped. A tracking reference is optional. Reopen the purchase as the buyer to see the same reference and shipment date.

With the local API and workers running, `python3 scripts/demo-setup.py --status` reports the demo accounts and listings. Run `python3 scripts/demo-setup.py` to provision missing fixtures, or add `--restock` to replace demo listings that were sold. The demo account passwords stay in the private local file `backend/.local/demo-accounts.json`. Use the [operator runbook](backend/README.md#operator-recovery) for a held order and the [Phase 5 tracker](PHASE_5.md) for the review status.

## Try the local catalogue and vault

Open the [catalogue](http://127.0.0.1:3000/catalog) and search for `025`. Choose **Pikachu · Scarlet & Violet—151 · Reverse holo** to see the dated demo prices for that printing. Sign in and add two copies, leaving one cost blank and entering `0` on the other. The [vault](http://127.0.0.1:3000/vault) shows both copies, how many have a recorded cost, and how many have a matching price from the last 30 days.

On a fresh installation, follow the [database and API setup](backend/README.md) and [web setup](frontend/README.md). To upgrade an existing Phase 1 installation, start the local services with `make services`, then run the following from `backend/` using the existing local environment. Restart FastAPI and rebuild and restart the web app after upgrading.

```sh
set -a
. .local/backend.env
set +a
uv run --locked alembic upgrade head
uv run --locked python -m scripts.import_catalog
```

The fixture has six printings and fifteen illustrative MYR prices. Reimporting it preserves the original dates. [Phase 2 scope and checks](PHASE_2.md)

## Local marketplace photo storage

Phase 3 uses a private bucket named `collectvault-listing-photos`. On an existing Phase 2 stack, run `make services-stop` once and then `make services` in the project root. The ordinary stop keeps the data volumes. On a fresh stack, use `make services` alone. It verifies that Storage has no published port and that its bucket is private and restricted to processed JPEGs.

In the local API shell, supply the Storage key from this stack before starting the process. Run this in the project root with shell tracing off. Start the web app from a separate shell.

```sh
export COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY="$(npx --yes supabase@3.5.0 status -o json | python3 -c 'import json,sys; print(json.load(sys.stdin)["SERVICE_ROLE_KEY"])')"
```

After the database migration, run `make media-worker` in a separate terminal. It checks for abandoned uploads and retries removed objects every minute. Keep it running alongside the API and web app. Ctrl+C stops it. The worker uses the local backend environment and obtains its own Storage key.

Open the [marketplace](http://127.0.0.1:3000/marketplace) to browse. Sign in and open [seller inventory](http://127.0.0.1:3000/seller/listings) to publish a card. [Phase 3 progress and acceptance checks](PHASE_3.md)

## Local sandbox checkout

Phase 4 adds checkout through the Stripe sandbox. No real money moves, and buyers enter made-up delivery details. It needs a Stripe sandbox secret key (`sk_test_…`) and the [Stripe CLI](https://docs.stripe.com/stripe-cli) to forward payment notifications to the local API. The API refuses to start with a live key. Without Stripe settings it still serves everything else and declines new reservations.

Upgrade the database, then run the API, the checkout worker and `stripe listen` as described in the [backend checkout runbook](backend/README.md#phase-4-checkout-and-payment-reconciliation). Keep the media worker running too. Supply the key and the forwarding secret through the process environment only, never in a project file.

Sign in, open a card in the [marketplace](http://127.0.0.1:3000/marketplace) and choose **Buy this card**. Pay on Stripe's page with test card `4242 4242 4242 4242`, any future expiry and any security code. Card `4000 0000 0000 0002` is declined. The order page shows the result once the API has verified it with Stripe. [Phase 4 progress and acceptance checks](PHASE_4.md)

## Create a local demo account

Open [CollectVault](http://127.0.0.1:3000) on the Mac running the project. Choose sign up, enter synthetic credentials, and open the confirmation email in the [local inbox](http://127.0.0.1:54324). Follow the link in the same browser to view your account.

To restart the stack, run `make services` from this directory. Start [FastAPI](backend/README.md) and the [web app](frontend/README.md) using their local setup instructions. For an existing setup, load `backend/.local/backend.env` in the API shell before starting it. Phase 1 uses local services only.

[Phase 1 status and acceptance checks](PHASE_1_PLAN.md)

| Document | Use it to |
| --- | --- |
| [PRD.md](PRD.md) | Understand the product scope, recruitment context, assumptions and acceptance criteria |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Set up application boundaries, integrations, security and deployment |
| [DATABASE.md](DATABASE.md) | Implement the schema, inventory locks and payment invariants |
| [API_SPEC.md](API_SPEC.md) | Implement the REST contract, client behavior, errors and payloads |
| [WORKFLOWS.md](WORKFLOWS.md) | Trace browsing, vault, listing, checkout, recovery and fulfilment |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Sequence the builds, tests and demo release |
| [Agent roster](agents/README.md) | Start the Muse lead, assign work and apply role permissions |

Read the PRD first. Use the database document for persisted state and invariants, the API spec for the wire format and the workflows for permitted transitions. When changing a behavior, update the affected documents and implementation tests together. The web app generates its typed API client from FastAPI’s OpenAPI export.

**Demo assumptions** — Malaysian Ringgit, English-language raw Pokémon singles, one unit per listing and one listing per order. Demo users use synthetic shipping details and test payment cards. Prices and chart data are labelled with their origin. The earlier product design proposed a broader marketplace, recognition and mobile product. This package defines a smaller first release around the user’s web-first direction.

**Design inputs** — The recruiter screenshot in the original chat and the subsequent design discussion. The screenshot is recruitment context. The PRD records the CollectVault decisions derived from the discussion. [System Design Web App](chatgpt-conversation://6b10a5e0-1fc4-83ec-872a-56f8438e6292)
