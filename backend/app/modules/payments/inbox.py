"""Durable Stripe webhook inbox. An event only wakes reconciliation; its contents never set order state."""

import logging
import re
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from app.integrations.stripe_gateway import InvalidWebhook, WebhookEvent
from app.modules.checkout.tables import payment_attempts, stripe_events
from app.modules.payments.jobs import wake

logger = logging.getLogger("collectvault.payments")
EVENT_ID = re.compile(r"^evt_[A-Za-z0-9_]{1,250}$")
SESSION_ID = re.compile(r"^cs_test_[A-Za-z0-9_]{1,250}$")


def _uuid(value) -> UUID | None:
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def ingest(engine: Engine, event: WebhookEvent) -> str:
    """Store the first verified receipt of a relevant event and wake its job in the same transaction.

    Returns `ignored`, `duplicate`, `stored` or `unresolved`. This transaction never takes listing locks.
    """
    if event.session is None:
        return "ignored"
    if not EVENT_ID.fullmatch(event.id) or not SESSION_ID.fullmatch(event.session["id"]):
        raise InvalidWebhook
    session_id = event.session["id"]
    metadata = event.session.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    order_ref, attempt_ref = metadata.get("order_id"), metadata.get("attempt_id")
    with engine.begin() as connection:
        attempt_id = None
        if _uuid(order_ref) and _uuid(attempt_ref):
            attempt_id = connection.scalar(sa.select(payment_attempts.c.id).where(
                payment_attempts.c.id == _uuid(attempt_ref), payment_attempts.c.order_id == _uuid(order_ref),
            ))
        if attempt_id is None:
            attempt_id = connection.scalar(
                sa.select(payment_attempts.c.id).where(payment_attempts.c.stripe_session_id == session_id)
            )
        if attempt_id is None and order_ref is None and attempt_ref is None:
            return "ignored"  # Not a CollectVault session.
        stored = connection.execute(
            insert(stripe_events)
            .values(event_id=event.id, type=event.type, session_id=session_id, attempt_id=attempt_id)
            .on_conflict_do_nothing(index_elements=[stripe_events.c.event_id])
            .returning(stripe_events.c.event_id)
        ).scalar_one_or_none()
        if stored is None:
            return "duplicate"
        if attempt_id is None:
            logger.warning("stripe event unresolved event_id=%s type=%s", event.id, event.type)
            return "unresolved"
        wake(connection, attempt_id)
    logger.info("stripe event stored event_id=%s type=%s attempt_id=%s", event.id, event.type, attempt_id)
    return "stored"
