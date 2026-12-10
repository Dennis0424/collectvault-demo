"""Shared checkout reconciliation.

Every change to a hold, payment attempt or provider binding happens here under the aggregate locks in the
documented order: listing, order, reservation, payment attempt, then job. Provider calls run between
transactions. The worker and the operator recovery command both use `apply_observations`.

An attempt can learn of more than one Checkout Session carrying its order and attempt metadata: the bound one,
others linked by verified webhooks, or one an operator names. All of them are then retrieved and judged
together. A verified payment on the bound session still confirms, and every other session is recorded as an
incident. The worker never releases the hold while sessions conflict. Only the operator command may release,
and only when every known session is verified closed and unpaid.
"""

import logging
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TypeVar
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine, RowMapping
from sqlalchemy.exc import DBAPIError

from app.integrations.stripe_gateway import (
    IntentObservation, LiveModeObject, MalformedProviderObject, ProviderAmbiguous, ProviderRejected,
    SessionObservation, StripeError, StripeGateway,
)
from app.modules.checkout.evidence import STICKY_RANK, Outcome, classify_session, evaluate, frozen_request
from app.modules.checkout.tables import checkout_jobs, orders, payment_attempts, reservations, stripe_events
from app.modules.marketplace.tables import audit_events, listings
from app.modules.payments.jobs import wake

logger = logging.getLogger("collectvault.checkout")
now = sa.func.clock_timestamp

POLL_SECONDS = 30
REVIEW_GRACE = timedelta(minutes=2)
MAX_BACKOFF_SECONDS = 300
RETRYABLE_SQLSTATES = {"40P01", "55P03", "40001"}
# Review codes that only described a missing or uncertain binding. A verified bind resolves them.
CLEARED_BY_BIND = frozenset({"creation_unknown", "session_not_found", "create_rejected"})
CLEARED_BY_READ = frozenset({"session_not_found", "provider_rejected", "malformed_provider_object"})
T = TypeVar("T")


@dataclass(frozen=True)
class Aggregate:
    listing: RowMapping
    order: RowMapping
    reservation: RowMapping
    attempt: RowMapping
    now: datetime


@dataclass(frozen=True)
class Observed:
    """A freshly retrieved Checkout Session and, once it is no longer open, its PaymentIntent."""

    session: SessionObservation
    intent: IntentObservation | None


@dataclass(frozen=True)
class Schedule:
    """When the job should run next. `delay=None` parks it until a wake."""

    delay: float | None
    failed: bool = False
    error_code: str | None = None


PARK = Schedule(None)


def transact(engine: Engine, work: Callable[[Connection], T], *, attempts: int = 3) -> T:
    """Run a transaction with no external side effects, retrying a deadlock or lock timeout."""
    for attempt in range(attempts):
        try:
            with engine.begin() as connection:
                connection.execute(sa.text("SET LOCAL lock_timeout = '10s'"))
                return work(connection)
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) in RETRYABLE_SQLSTATES and attempt + 1 < attempts:
                time.sleep(0.05 * (attempt + 1))
                continue
            raise
    raise AssertionError("unreachable")


def lock_aggregate(connection: Connection, attempt_id: UUID) -> Aggregate:
    ids = connection.execute(
        sa.select(payment_attempts.c.order_id, orders.c.listing_id)
        .select_from(payment_attempts.join(orders, orders.c.id == payment_attempts.c.order_id))
        .where(payment_attempts.c.id == attempt_id)
    ).one()
    listing = connection.execute(
        sa.select(listings).where(listings.c.id == ids.listing_id).with_for_update()
    ).mappings().one()
    order = connection.execute(sa.select(orders).where(orders.c.id == ids.order_id).with_for_update()).mappings().one()
    reservation = connection.execute(
        sa.select(reservations).where(reservations.c.order_id == ids.order_id).with_for_update()
    ).mappings().one()
    attempt = connection.execute(
        sa.select(payment_attempts).where(payment_attempts.c.id == attempt_id).with_for_update()
    ).mappings().one()
    return Aggregate(listing, order, reservation, attempt, connection.scalar(sa.select(now())))


def known_sessions(connection: Connection, attempt_id: UUID, bound: str | None) -> set[str]:
    """The bound session plus every session a verified webhook linked to this attempt.

    Read under the attempt lock, this set is complete: storing an event for the attempt needs a key-share lock
    on the attempt row through its foreign key, so it waits for the aggregate transaction to finish.
    """
    linked = set(connection.scalars(
        sa.select(stripe_events.c.session_id).where(stripe_events.c.attempt_id == attempt_id).distinct()
    ))
    return linked | {bound} if bound else linked


def audit(connection: Connection, action: str, order_id: UUID, details: dict, actor_id: UUID | None = None):
    # Identifiers and codes only: never an address, a checkout URL or a secret.
    connection.execute(audit_events.insert().values(
        id=uuid4(), actor_id=actor_id, action=action, target_type="order", target_id=order_id, details=details,
    ))


def _attempt(connection: Connection, aggregate: Aggregate, **values):
    connection.execute(payment_attempts.update().where(payment_attempts.c.id == aggregate.attempt["id"]).values(
        **values, updated_at=now(),
    ))


def current_review(connection: Connection, aggregate: Aggregate) -> str | None:
    # Re-read under the attempt lock: an earlier step of the same transaction may have changed it.
    return connection.scalar(
        sa.select(payment_attempts.c.review_code).where(payment_attempts.c.id == aggregate.attempt["id"])
    )


def _review_after_terminal(connection: Connection, aggregate: Aggregate):
    code = current_review(connection, aggregate)
    return code if code in STICKY_RANK else None


def flag_review(
    connection: Connection, aggregate: Aggregate, code: str, *, source: str, incident: bool = False,
    session_id: str | None = None, details: dict | None = None,
) -> bool:
    """Set a review code and audit it once. A sticky code is only replaced by a higher-ranked one."""
    current = current_review(connection, aggregate)
    if current == code or (current in STICKY_RANK and STICKY_RANK.get(code, 0) <= STICKY_RANK[current]):
        return False
    _attempt(connection, aggregate, review_code=code, last_checked_at=now())
    audit(connection, "payment_incident" if incident else "payment_review", aggregate.order["id"], {
        "attempt_id": str(aggregate.attempt["id"]), "review_code": code, "source": source,
        "session_id": session_id or aggregate.attempt["stripe_session_id"], **(details or {}),
    })
    logger.warning(
        "checkout review order_id=%s attempt_id=%s code=%s", aggregate.order["id"], aggregate.attempt["id"], code,
    )
    return True


def release(
    connection: Connection, aggregate: Aggregate, reason: str, *, source: str, evidence: dict,
    actor_id: UUID | None = None,
):
    order_id = aggregate.order["id"]
    review_code = _review_after_terminal(connection, aggregate)
    connection.execute(orders.update().where(orders.c.id == order_id).values(
        status="cancelled", closed_reason=reason, updated_at=now(),
    ))
    _attempt(
        connection, aggregate, state="closed_unpaid", checkout_url=None, last_checked_at=now(), review_code=review_code,
    )
    connection.execute(reservations.update().where(reservations.c.order_id == order_id).values(
        status="released", closed_at=now(), updated_at=now(),
    ))
    # Releasing the hold keeps the listing's visibility state, for example moderated.
    connection.execute(listings.update().where(listings.c.id == aggregate.listing["id"]).values(
        version=listings.c.version + 1, updated_at=now(),
    ))
    audit(connection, "payment_closed_unpaid", order_id, {
        "attempt_id": str(aggregate.attempt["id"]), "session_id": evidence.get("session_id"),
        "closed_reason": reason, "source": source, **evidence,
    }, actor_id)
    logger.info("checkout released order_id=%s reason=%s source=%s", order_id, reason, source)


def _advance_unstarted(connection: Connection, aggregate: Aggregate) -> bool:
    """Start or close an unstarted attempt, or park it in review if a session is already known."""
    attempt, order = aggregate.attempt, aggregate.order
    if attempt["state"] != "unstarted" or order["status"] != "pending_payment":
        return True  # The worker must read the latest state before deciding what to do next.
    # Read after locking the attempt. A webhook can arrive after the worker's initial snapshot.
    known = known_sessions(connection, attempt["id"], attempt["stripe_session_id"])
    if known:
        if len(known) == 1:
            flag_review(connection, aggregate, "session_before_marker", source="worker", session_id=next(iter(known)))
        else:
            flag_review(connection, aggregate, "conflicting_session", source="worker",
                        details={"session_ids": sorted(known)})
        return False
    if order["cancel_requested_at"] is not None or aggregate.now >= attempt["create_until"]:
        release(
            connection, aggregate, order["cancel_request_reason"] or "setup_timeout",
            source="worker", evidence={"basis": "never_started"},
        )
    else:
        # Provider creation may start only after this marker commits.
        _attempt(connection, aggregate, state="creating", creation_started_at=now())
    return True


def confirm(
    connection: Connection, aggregate: Aggregate, session: SessionObservation, intent: IntentObservation, *,
    source: str, actor_id: UUID | None = None,
) -> str:
    if aggregate.listing["status"] not in ("active", "moderated"):
        flag_review(connection, aggregate, "listing_state", source=source)
        return "review"
    order_id = aggregate.order["id"]
    review_code = _review_after_terminal(connection, aggregate)
    connection.execute(orders.update().where(orders.c.id == order_id).values(
        status="confirmed", confirmed_at=now(), updated_at=now(),
    ))
    _attempt(
        connection, aggregate, state="captured", stripe_payment_intent_id=intent.id, checkout_url=None,
        last_checked_at=now(), review_code=review_code,
    )
    connection.execute(reservations.update().where(reservations.c.order_id == order_id).values(
        status="consumed", closed_at=now(), updated_at=now(),
    ))
    # Payment wins over a pending cancellation or a moderation hide.
    connection.execute(listings.update().where(listings.c.id == aggregate.listing["id"]).values(
        status="sold", version=listings.c.version + 1, updated_at=now(),
    ))
    audit(connection, "payment_captured", order_id, {
        "attempt_id": str(aggregate.attempt["id"]), "session_id": session.id, "payment_intent_id": intent.id,
        "amount_minor": aggregate.order["total_minor"], "currency": "MYR", "source": source,
    }, actor_id)
    logger.info("checkout confirmed order_id=%s source=%s", order_id, source)
    return "confirmed"


def _terminal(connection: Connection, aggregate: Aggregate, observed: dict[str, Observed], *, source: str) -> str:
    """Re-check a terminal order. Identical evidence is a no-op; anything contradicting it is an incident."""
    order, attempt = aggregate.order, aggregate.attempt
    bound = attempt["stripe_session_id"]
    result = "noop"
    for session_id in sorted(observed):
        seen = observed[session_id]
        if session_id == bound:
            outcome = evaluate(order, attempt, seen.session, seen.intent)
            same = (
                (order["status"] == "confirmed" and outcome.kind == "captured"
                 and seen.intent is not None and seen.intent.id == attempt["stripe_payment_intent_id"])
                or (order["status"] == "cancelled" and outcome.kind == "closed_unpaid")
            )
            if same or outcome.kind in ("open", "pending"):
                # Reapplying a terminal result is a no-op and an open observation never reopens an order.
                continue
            code = outcome.code if outcome.kind == "mismatch" else "terminal_contradiction"
        else:
            paid = classify_session(seen.session, seen.intent) == "paid"
            code = "stray_session_paid" if paid else "conflicting_session"
        flag_review(connection, aggregate, code, source=source, incident=True, session_id=session_id)
        result = "contradiction"
    return result


def _single(
    connection: Connection, aggregate: Aggregate, seen: Observed, *, source: str, actor_id: UUID | None,
) -> str:
    """The only session known for a pending order: bind, confirm or release on verified evidence."""
    order, attempt = aggregate.order, aggregate.attempt
    session, intent = seen.session, seen.intent
    outcome = evaluate(order, attempt, session, intent)
    if outcome.kind == "mismatch":
        flag_review(connection, aggregate, outcome.code, source=source, session_id=session.id)
        return "review"
    if attempt["state"] == "unstarted":
        flag_review(connection, aggregate, "session_before_marker", source=source, session_id=session.id)
        return "review"

    values = {"last_checked_at": now()}
    bound = attempt["stripe_session_id"] is None
    if bound:
        values["stripe_session_id"] = session.id
    review = current_review(connection, aggregate)
    if (bound and review in CLEARED_BY_BIND) or (outcome.kind == "open" and review in CLEARED_BY_READ):
        values["review_code"] = None
    if outcome.kind == "open":
        if attempt["state"] == "creating":
            values["state"] = "open"
        if session.url and attempt["checkout_url"] is None:
            values["checkout_url"] = session.url
    _attempt(connection, aggregate, **values)
    if bound:
        logger.info("checkout bound order_id=%s attempt_id=%s source=%s", order["id"], attempt["id"], source)

    if outcome.kind == "captured":
        return confirm(connection, aggregate, session, intent, source=source, actor_id=actor_id)
    if outcome.kind == "closed_unpaid":
        release(
            connection, aggregate, order["cancel_request_reason"] or "expired", source=source, actor_id=actor_id,
            evidence={"basis": "verified_unpaid", "session_id": session.id},
        )
        return "released"
    if aggregate.now > aggregate.reservation["provider_expires_at"] + REVIEW_GRACE:
        flag_review(
            connection, aggregate, "open_past_expiry" if outcome.kind == "open" else outcome.code, source=source,
        )
        return "review_polling"
    return "bound" if bound else outcome.kind


def _conflict(
    connection: Connection, aggregate: Aggregate, known: set[str], observed: dict[str, Observed], *,
    source: str, actor_id: UUID | None, settle: bool, proposed: str | None,
) -> str:
    """Several sessions carry this pending order. Keep the hold unless the evidence settles every one of them."""
    order, attempt = aggregate.order, aggregate.attempt
    bound = attempt["stripe_session_id"]
    flag_review(connection, aggregate, "conflicting_session", source=source, details={"session_ids": sorted(known)})
    primary_id = bound or (proposed if proposed in observed else None)
    others = {
        session_id: classify_session(observed[session_id].session, observed[session_id].intent)
        if session_id in observed else "unobserved"
        for session_id in sorted(known - {primary_id})
    }
    for session_id, money in others.items():
        if money == "paid":
            flag_review(connection, aggregate, "stray_session_paid", source=source, incident=True, session_id=session_id)
    _attempt(connection, aggregate, last_checked_at=now())

    primary = observed.get(primary_id) if primary_id is not None else None
    outcome = None
    if primary is not None and attempt["state"] != "unstarted":
        outcome = evaluate(order, attempt, primary.session, primary.intent)
    if outcome is not None and outcome.kind == "mismatch":
        flag_review(connection, aggregate, outcome.code, source=source, session_id=primary_id)
        return "review"
    if outcome is not None and outcome.kind == "captured":
        # A verified payment on the attempt's own session wins. The other sessions stay on record as incidents.
        if bound is None:
            _attempt(connection, aggregate, stripe_session_id=primary_id)
        result = confirm(connection, aggregate, primary.session, primary.intent, source=source, actor_id=actor_id)
        if result == "confirmed":
            for session_id, money in others.items():
                audit(connection, "payment_incident", order["id"], {
                    "attempt_id": str(attempt["id"]), "review_code": "conflicting_session", "session_id": session_id,
                    "evidence": money, "source": source,
                }, actor_id)
        return result
    if (
        settle and outcome is not None and outcome.kind == "closed_unpaid"
        and all(money == "closed_unpaid" for money in others.values())
    ):
        if bound is None:
            _attempt(connection, aggregate, stripe_session_id=primary_id)
        release(
            connection, aggregate, order["cancel_request_reason"] or "expired", source=source, actor_id=actor_id,
            evidence={
                "basis": "verified_unpaid_every_session", "session_id": primary_id, "other_session_ids": list(others),
            },
        )
        return "released"
    states = [*others.values(), *([outcome.kind if outcome else "unobserved"] if primary_id else [])]
    # Keep reading while a session can still change. Otherwise wait for the operator.
    return "review_polling" if any(state not in ("closed_unpaid", "paid") for state in states) else "review"


def apply_observations(
    connection: Connection, aggregate: Aggregate, observations: Iterable[Observed], *, source: str,
    actor_id: UUID | None = None, settle: bool = False, proposed: str | None = None,
) -> str:
    """Commit what fresh provider evidence proves, judged against the locked rows and every known session.

    `settle` is for the operator command: it may release a conflicting attempt once every known session is
    verified closed and unpaid. `proposed` is the session an operator names for an attempt with no binding yet.
    """
    order, attempt = aggregate.order, aggregate.attempt
    observed = {seen.session.id: seen for seen in observations}
    if not observed:
        return "noop"
    if order["status"] != "pending_payment":
        return _terminal(connection, aggregate, observed, source=source)
    known = known_sessions(connection, attempt["id"], attempt["stripe_session_id"]) | set(observed)
    if len(known) > 1:
        return _conflict(
            connection, aggregate, known, observed, source=source, actor_id=actor_id, settle=settle, proposed=proposed,
        )
    (seen,) = observed.values()
    return _single(connection, aggregate, seen, source=source, actor_id=actor_id)


def apply_observation(
    connection: Connection, aggregate: Aggregate, session: SessionObservation, intent: IntentObservation | None,
    *, source: str, actor_id: UUID | None = None,
) -> str:
    """Apply one session's evidence. Other known sessions still count, unobserved, against a release."""
    return apply_observations(connection, aggregate, [Observed(session, intent)], source=source, actor_id=actor_id)


@dataclass(frozen=True)
class Snapshot:
    row: RowMapping
    candidates: list[str]


def read_snapshot(engine: Engine, attempt_id: UUID) -> Snapshot | None:
    query = (
        sa.select(
            orders.c.status, orders.c.cancel_requested_at, orders.c.total_minor,
            payment_attempts, reservations.c.provider_expires_at,
            sa.func.coalesce(checkout_jobs.c.failure_count, 0).label("failure_count"), now().label("now"),
        )
        .select_from(
            payment_attempts.join(orders, orders.c.id == payment_attempts.c.order_id)
            .join(reservations, reservations.c.order_id == orders.c.id)
            .outerjoin(checkout_jobs, checkout_jobs.c.attempt_id == payment_attempts.c.id)
        )
        .where(payment_attempts.c.id == attempt_id)
    )
    with engine.connect() as connection:
        row = connection.execute(query).mappings().one_or_none()
        if row is None:
            return None
        candidates = list(connection.scalars(
            sa.select(stripe_events.c.session_id).where(stripe_events.c.attempt_id == attempt_id)
            .distinct().order_by(stripe_events.c.session_id)
        ))
    return Snapshot(row, candidates)


def backoff(failures: int) -> float:
    return min(5 * 2 ** min(failures, 10), MAX_BACKOFF_SECONDS) * random.uniform(0.8, 1.2)


def _review(engine: Engine, attempt_id: UUID, code: str, *, incident: bool = False, details: dict | None = None):
    transact(engine, lambda c: flag_review(
        c, lock_aggregate(c, attempt_id), code, source="worker", incident=incident, details=details,
    ))


def observe(
    gateway: StripeGateway, session_id: str, *, expire: bool = False, session: SessionObservation | None = None,
) -> Observed:
    """Retrieve a session, asking Stripe to expire it first when cancelling, and its PaymentIntent once closed."""
    session = session or gateway.retrieve_session(session_id)
    if expire and session.status == "open":
        try:
            gateway.expire_session(session_id)
        except (ProviderAmbiguous, ProviderRejected):
            pass  # A fresh retrieval decides the outcome either way.
        session = gateway.retrieve_session(session_id)
    intent = (
        gateway.retrieve_payment_intent(session.payment_intent)
        if session.payment_intent and session.status != "open" else None
    )
    return Observed(session, intent)


def _poll_delay(row: RowMapping, result: str) -> float:
    remaining = (row["provider_expires_at"] - row["now"]).total_seconds()
    if result == "review_polling":
        return backoff(row["failure_count"] + 3)
    if row["cancel_requested_at"] is not None:
        return 5.0
    if remaining > 0:
        return max(1.0, min(POLL_SECONDS, remaining + 2))
    return POLL_SECONDS


def _verify_terminal(engine: Engine, gateway: StripeGateway, snapshot: Snapshot) -> Schedule:
    """A woken terminal job re-reads every known session. Identical evidence is a no-op; contradictions are flagged."""
    row = snapshot.row
    observed = []
    for session_id in sorted({*snapshot.candidates, row["stripe_session_id"]} - {None}):
        try:
            observed.append(observe(gateway, session_id))
        except StripeError:
            continue
    if observed:
        transact(engine, lambda c: apply_observations(c, lock_aggregate(c, row["id"]), observed, source="worker"))
    return PARK


def _work_conflict(engine: Engine, gateway: StripeGateway, snapshot: Snapshot) -> Schedule:
    """Several sessions carry this pending order: read all of them and judge them together. Never release here."""
    row = snapshot.row
    attempt_id, bound = row["id"], row["stripe_session_id"]
    known = sorted({*snapshot.candidates, bound} - {None})
    # Flag first, which also hides the payment link, so a provider outage cannot delay it.
    _review(engine, attempt_id, "conflicting_session", details={"session_ids": known})
    observed = []
    for session_id in known:
        try:
            observed.append(observe(
                gateway, session_id, expire=session_id == bound and row["cancel_requested_at"] is not None,
            ))
        except ProviderAmbiguous as error:
            logger.info("checkout provider retry attempt_id=%s code=%s", attempt_id, error.code)
            return Schedule(backoff(row["failure_count"]), failed=True, error_code=error.code)
        except StripeError as error:
            # Left unobserved: it can never count as closed and unpaid.
            logger.warning("checkout session unreadable attempt_id=%s code=%s", attempt_id, error.code)
    result = "review_polling"
    if observed:
        result = transact(engine, lambda c: apply_observations(
            c, lock_aggregate(c, attempt_id), observed, source="worker",
        ))
    return Schedule(backoff(row["failure_count"] + 3)) if result == "review_polling" else PARK


def run_job(engine: Engine, gateway: StripeGateway, attempt_id: UUID, *, steps: int = 5) -> Schedule:
    """Advance one attempt as far as current evidence allows and return its next schedule."""
    for _ in range(steps):
        snapshot = read_snapshot(engine, attempt_id)
        if snapshot is None:
            return PARK
        row = snapshot.row
        if row["status"] != "pending_payment":
            return _verify_terminal(engine, gateway, snapshot)
        if row["state"] == "unstarted":
            if not transact(engine, lambda c: _advance_unstarted(c, lock_aggregate(c, attempt_id))):
                return PARK
            continue

        bound = row["stripe_session_id"]
        others = [candidate for candidate in snapshot.candidates if candidate != bound]
        if (bound is None and len(others) > 1) or (bound is not None and others):
            return _work_conflict(engine, gateway, snapshot)
        stage = "retrieve"
        try:
            if bound is None:
                if others:
                    seen = observe(gateway, others[0])
                elif row["now"] < row["create_until"]:
                    stage = "create"
                    created = gateway.create_session(frozen_request(row), row["stripe_create_key"])
                    stage = "retrieve"
                    seen = observe(gateway, created.id, session=created)
                else:
                    _review(engine, attempt_id, "creation_unknown")
                    return PARK
            else:
                seen = observe(gateway, bound, expire=row["cancel_requested_at"] is not None)
        except ProviderAmbiguous as error:
            # Includes a same-key create that Stripe still reports as in progress (409): the result is unknown.
            delay = backoff(row["failure_count"])
            if bound is None:
                # Keep retries of the same create inside the window so the cutoff is honoured promptly.
                delay = min(delay, max(1.0, (row["create_until"] - row["now"]).total_seconds()))
            logger.info("checkout provider retry attempt_id=%s code=%s", attempt_id, error.code)
            return Schedule(delay, failed=True, error_code=error.code)
        except ProviderRejected as error:
            _review(engine, attempt_id, "create_rejected" if stage == "create" else (
                "session_not_found" if error.code == "stripe_resource_missing" else "provider_rejected"))
            if bound is not None:
                return Schedule(backoff(row["failure_count"]), failed=True, error_code=error.code)
            return PARK
        except LiveModeObject:
            _review(engine, attempt_id, "live_mode_object", incident=True)
            return PARK
        except MalformedProviderObject as error:
            _review(engine, attempt_id, "malformed_provider_object")
            return Schedule(backoff(row["failure_count"]), failed=True, error_code=error.code)

        result = transact(engine, lambda c: apply_observations(c, lock_aggregate(c, attempt_id), [seen], source="worker"))
        if result in ("confirmed", "released", "noop", "contradiction", "review"):
            return PARK
        if result == "bound" and row["cancel_requested_at"] is not None and seen.session.status == "open":
            continue  # Expire the newly discovered session in the next step.
        return Schedule(_poll_delay(row, result))
    return Schedule(1.0)


def snapshot_order(engine: Engine, order_id: UUID) -> RowMapping | None:
    with engine.connect() as connection:
        return connection.execute(
            sa.select(payment_attempts, orders.c.status.label("order_status"), orders.c.total_minor)
            .select_from(payment_attempts.join(orders, orders.c.id == payment_attempts.c.order_id))
            .where(payment_attempts.c.order_id == order_id)
        ).mappings().one_or_none()


def operator_reconcile(
    engine: Engine, gateway: StripeGateway, order_id: UUID, session_id: str, *, apply: bool, operator: str,
) -> dict:
    """Read the named session and every other session known for the order, validate them against the frozen
    attempt and apply only verified evidence through `apply_observations`.

    With a conflict, a verified payment on the bound session confirms, and release needs every known session
    verified closed and unpaid. Anything else stays in review.
    """
    row = snapshot_order(engine, order_id)
    if row is None:
        return {"result": "order_not_found"}
    named = gateway.retrieve_session(session_id)
    report = {
        "order_id": str(order_id), "attempt_id": str(row["id"]), "session_id": named.id,
        "order_status": row["order_status"], "attempt_state": row["state"], "review_code": row["review_code"],
        "session_status": named.status, "payment_status": named.payment_status,
    }
    if named.metadata.get("order_id") != str(order_id):
        return report | {"result": "session_not_for_order"}
    with engine.connect() as connection:
        known = known_sessions(connection, row["id"], row["stripe_session_id"]) | {named.id}
    observed = [observe(gateway, known_id, session=named if known_id == named.id else None) for known_id in sorted(known)]
    seen = next(item for item in observed if item.session.id == named.id)
    outcome: Outcome = evaluate({"id": order_id, "total_minor": row["total_minor"]}, row, seen.session, seen.intent)
    report |= {
        "intent_status": seen.intent.status if seen.intent else None, "evidence": outcome.kind,
        "evidence_code": outcome.code, "conflict": len(known) > 1,
        "sessions": [
            {
                "session_id": item.session.id, "bound": item.session.id == row["stripe_session_id"],
                "named": item.session.id == named.id, "session_status": item.session.status,
                "payment_status": item.session.payment_status,
                "intent_status": item.intent.status if item.intent else None,
                "money": classify_session(item.session, item.intent),
            }
            for item in observed
        ],
    }
    if not apply:
        return report | {"result": "dry_run"}

    def work(connection: Connection) -> str:
        aggregate = lock_aggregate(connection, row["id"])
        proposed = named.id if aggregate.attempt["stripe_session_id"] is None else None
        result = apply_observations(
            connection, aggregate, observed, source="operator", settle=True, proposed=proposed,
        )
        audit(connection, "operator_reconciliation", order_id, {
            "attempt_id": str(row["id"]), "session_id": named.id, "result": result, "operator": operator,
            "session_ids": sorted(known),
        })
        wake(connection, row["id"])
        return result

    return report | {"result": transact(engine, work)}
