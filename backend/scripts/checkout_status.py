"""Read-only checkout operations view. Needs only COLLECTVAULT_DATABASE_URL.

    uv run --locked python -m scripts.checkout_status                    # queue, holds, review, inbox and demo counts
    uv run --locked python -m scripts.checkout_status --order-id UUID    # one order's session, order and listing

Prints identifiers, states, counts and ages only. It never prints a checkout URL, a shipping address, a tracking
reference or a secret. The `demo` section is counted from stored rows only: requests that were rejected before
anything was written (for example a reservation conflict) leave no row and are not counted.
"""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import sqlalchemy as sa

from app.db import postgres_engine
from app.modules.checkout.tables import checkout_jobs, orders, payment_attempts, reservations, stripe_events
from app.modules.marketplace.tables import listings
from app.worker import DEFAULT_HEARTBEAT


def _iso(value):
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def order_state(connection, order_id: UUID) -> dict | None:
    row = connection.execute(
        sa.select(
            orders.c.id, orders.c.status, orders.c.closed_reason, orders.c.cancel_request_reason,
            orders.c.confirmed_at, orders.c.shipped_at,
            (orders.c.tracking_reference.is_not(None)).label("tracking_reference_stored"),
            orders.c.total_minor, orders.c.listing_id,
            payment_attempts.c.id.label("attempt_id"), payment_attempts.c.state.label("attempt_state"),
            payment_attempts.c.stripe_session_id, payment_attempts.c.stripe_payment_intent_id,
            (payment_attempts.c.checkout_url.is_not(None)).label("checkout_url_stored"),
            payment_attempts.c.review_code, payment_attempts.c.last_checked_at,
            reservations.c.status.label("hold_status"), reservations.c.provider_expires_at,
            listings.c.status.label("listing_status"), listings.c.version.label("listing_version"),
            checkout_jobs.c.run_after, checkout_jobs.c.failure_count, checkout_jobs.c.last_error_code,
        )
        .select_from(
            orders.join(payment_attempts, payment_attempts.c.order_id == orders.c.id)
            .join(reservations, reservations.c.order_id == orders.c.id)
            .join(listings, listings.c.id == orders.c.listing_id)
            .join(checkout_jobs, checkout_jobs.c.attempt_id == payment_attempts.c.id)
        )
        .where(orders.c.id == order_id)
    ).mappings().one_or_none()
    if row is None:
        return None
    events = connection.execute(
        sa.select(stripe_events.c.event_id, stripe_events.c.type, stripe_events.c.received_at)
        .where(stripe_events.c.attempt_id == row["attempt_id"]).order_by(stripe_events.c.received_at)
    ).all()
    result = {key: (_iso(value) if isinstance(value, datetime) else str(value) if isinstance(value, UUID) else value)
              for key, value in row.items()}
    result["events"] = [{"event_id": e.event_id, "type": e.type, "received_at": _iso(e.received_at)} for e in events]
    return result


ORDER_STATUSES = ("pending_payment", "confirmed", "cancelled")
CLOSED_REASONS = ("buyer_cancelled", "moderated", "expired", "setup_timeout")


def demo_counts(connection, now: datetime) -> dict:
    """Release-measure counts from stored rows only."""
    by_status = dict(connection.execute(
        sa.select(orders.c.status, sa.func.count()).group_by(orders.c.status)
    ).all())
    reasons = dict(connection.execute(
        sa.select(orders.c.closed_reason, sa.func.count())
        .where(orders.c.closed_reason.is_not(None)).group_by(orders.c.closed_reason)
    ).all())
    shipped, unshipped = connection.execute(
        sa.select(
            sa.func.count().filter(orders.c.shipped_at.is_not(None)),
            sa.func.count().filter(orders.c.shipped_at.is_(None)),
        ).where(orders.c.status == "confirmed")
    ).one()
    held, oldest, overdue = connection.execute(
        sa.select(
            sa.func.count(), sa.func.min(reservations.c.created_at),
            sa.func.count().filter(reservations.c.provider_expires_at < now),
        ).where(reservations.c.status == "held")
    ).one()
    reviews = connection.execute(
        sa.select(orders.c.status, payment_attempts.c.review_code, sa.func.count())
        .select_from(payment_attempts.join(orders, orders.c.id == payment_attempts.c.order_id))
        .where(payment_attempts.c.review_code.is_not(None))
        .group_by(orders.c.status, payment_attempts.c.review_code)
    ).all()
    by_code: dict[str, int] = {}
    for _, code, number in reviews:
        by_code[code] = by_code.get(code, 0) + number
    return {
        "checkout_starts": sum(by_status.values()),
        "orders_by_status": {status: by_status.get(status, 0) for status in ORDER_STATUSES},
        "closed_reasons": {reason: reasons.get(reason, 0) for reason in CLOSED_REASONS},
        "confirmed_orders": by_status.get("confirmed", 0),
        "shipped_orders": shipped,
        "unshipped_confirmed_orders": unshipped,
        "held_reservations": held,
        "oldest_hold_age_seconds": round((now - oldest).total_seconds(), 1) if oldest else None,
        "holds_past_provider_expiry": overdue,
        "review_cases": {
            "pending_orders": sum(number for status, _, number in reviews if status == "pending_payment"),
            "terminal_orders": sum(number for status, _, number in reviews if status != "pending_payment"),
            "by_code": dict(sorted(by_code.items())),
        },
    }


def summary(connection) -> dict:
    now = connection.scalar(sa.select(sa.func.clock_timestamp()))
    held = connection.execute(
        sa.select(sa.func.count(), sa.func.min(reservations.c.created_at)).where(reservations.c.status == "held")
    ).one()
    due = connection.execute(
        sa.select(sa.func.count(), sa.func.min(checkout_jobs.c.run_after)).where(checkout_jobs.c.run_after <= now)
    ).one()
    review = connection.execute(
        sa.select(payment_attempts.c.order_id, payment_attempts.c.id, payment_attempts.c.review_code,
                  payment_attempts.c.state, payment_attempts.c.stripe_session_id, orders.c.status.label("order_status"))
        .join(orders, orders.c.id == payment_attempts.c.order_id)
        .where(payment_attempts.c.review_code.is_not(None)).order_by(payment_attempts.c.updated_at)
    ).all()
    unresolved = connection.execute(
        sa.select(stripe_events.c.event_id, stripe_events.c.type, stripe_events.c.session_id, stripe_events.c.received_at)
        .where(stripe_events.c.attempt_id.is_(None)).order_by(stripe_events.c.received_at)
    ).all()
    leased = connection.scalar(sa.select(sa.func.count()).where(checkout_jobs.c.lease_until > now))
    heartbeat_path = Path(os.environ.get("COLLECTVAULT_WORKER_HEARTBEAT_FILE") or DEFAULT_HEARTBEAT)
    heartbeat_age = None
    if heartbeat_path.exists():
        beat = json.loads(heartbeat_path.read_text())["beat_at"]
        heartbeat_age = round((datetime.now(timezone.utc) - datetime.fromisoformat(beat)).total_seconds(), 1)
    return {
        "held_reservations": held[0],
        "oldest_hold_age_seconds": round((now - held[1]).total_seconds(), 1) if held[1] else None,
        "due_jobs": due[0],
        "oldest_due_age_seconds": round((now - due[1]).total_seconds(), 1) if due[1] else None,
        "leased_jobs": leased,
        "worker_heartbeat_age_seconds": heartbeat_age,
        "review": [
            {"order_id": str(r.order_id), "attempt_id": str(r.id), "review_code": r.review_code,
             "order_status": r.order_status, "attempt_state": r.state, "session_id": r.stripe_session_id}
            for r in review
        ],
        "unresolved_events": [
            {"event_id": e.event_id, "type": e.type, "session_id": e.session_id, "received_at": _iso(e.received_at)}
            for e in unresolved
        ],
        "demo": demo_counts(connection, now),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--order-id", type=UUID)
    args = parser.parse_args()
    engine = postgres_engine(os.environ["COLLECTVAULT_DATABASE_URL"])
    try:
        with engine.connect() as connection:
            report = order_state(connection, args.order_id) if args.order_id else summary(connection)
    finally:
        engine.dispose()
    if report is None:
        print(json.dumps({"result": "order_not_found"}))
        return 2
    print(json.dumps(report, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
