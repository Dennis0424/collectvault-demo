"""Operator recovery: reconcile one order from a named Stripe sandbox Checkout Session.

    uv run --locked python -m scripts.reconcile_checkout --order-id UUID --session-id cs_test_... --operator NAME
    uv run --locked python -m scripts.reconcile_checkout ... --apply

Dry run by default. The command retrieves the named session and every other session known for the order (the
bound one and any linked by verified webhooks), each with its PaymentIntent once closed. It validates them against
the order's frozen attempt and, with --apply, commits through the same locked reconciliation code as the worker.
It can only bind a matching session, confirm a verified payment or release a verified unpaid closure. When more
than one session carries the order (`conflict: true`), a verified payment on the bound session confirms, and a
release needs every known session verified closed and unpaid. A paid extra session never allows a release.
Anything else leaves the hold in review. Output contains identifiers and states only: no checkout URL, address or
secret. Exit status: 0 applied or no change needed, 2 evidence left in review (`review`, `review_polling`) or not
applicable, 1 provider or setup error.
"""

import argparse
import json
import re
import sys
from uuid import UUID

from app.config import LiveStripeKeyRefused, WorkerSettings
from app.db import postgres_engine
from app.integrations.stripe_gateway import StripeError, StripeSandboxGateway
from app.modules.checkout.reconcile import operator_reconcile

SETTLED = {"dry_run", "confirmed", "released", "noop", "bound", "open", "pending"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--order-id", type=UUID, required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--operator", required=True, help="Short operator label recorded in the audit event.")
    parser.add_argument("--apply", action="store_true", help="Commit verified evidence. Omit for a dry run.")
    args = parser.parse_args()
    if not re.fullmatch(r"cs_test_[A-Za-z0-9_]{1,250}", args.session_id):
        parser.error("--session-id must be a Stripe sandbox Checkout Session ID (cs_test_...).")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", args.operator):
        parser.error("--operator must be 1-40 letters, digits, dots, dashes or underscores.")
    try:
        settings = WorkerSettings.from_env()
    except (KeyError, ValueError, LiveStripeKeyRefused) as error:
        print(json.dumps({"result": "refused", "reason": type(error).__name__}))
        return 1
    engine = postgres_engine(settings.database_url)
    gateway = StripeSandboxGateway(settings.stripe_secret_key)
    try:
        report = operator_reconcile(
            engine, gateway, args.order_id, args.session_id, apply=args.apply, operator=args.operator,
        )
    except StripeError as error:
        print(json.dumps({"result": "provider_error", "code": error.code}))
        return 1
    finally:
        gateway.close()
        engine.dispose()
    print(json.dumps(report, sort_keys=True))
    return 0 if report["result"] in SETTLED else 2


if __name__ == "__main__":
    sys.exit(main())
