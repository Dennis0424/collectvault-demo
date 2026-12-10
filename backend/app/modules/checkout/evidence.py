"""Decide what a freshly retrieved Stripe Session and PaymentIntent prove about one payment attempt.

Pure functions: the caller supplies provider observations and the frozen database rows, then commits the
result under the aggregate locks. Nothing here trusts webhook bodies, redirects or local timers.
"""

from dataclasses import dataclass
from typing import Literal

from app.integrations.stripe_gateway import FrozenCreate, IntentObservation, SessionObservation
from app.modules.checkout.models import CreateParams

type OutcomeKind = Literal["open", "captured", "closed_unpaid", "pending", "mismatch"]
type SessionMoney = Literal["paid", "open", "closed_unpaid", "unresolved"]

# Review codes that a later good observation must not silently clear, by rank. A sticky code is only replaced
# by a higher-ranked one, so an incident is never downgraded and each escalation is audited once.
STICKY_RANK = {"conflicting_session": 1, "stray_session_paid": 2, "terminal_contradiction": 3}
STICKY_REVIEW = frozenset(STICKY_RANK)
# PaymentIntent states in which money was taken or may still be taken.
PAYMENT_TAKEN = frozenset({"succeeded", "processing", "requires_capture"})


@dataclass(frozen=True)
class Outcome:
    kind: OutcomeKind
    code: str | None = None


def frozen_request(attempt) -> FrozenCreate:
    params = CreateParams.model_validate(attempt["stripe_create_params"])
    return FrozenCreate(api_version=params.api_version, form=tuple(tuple(pair) for pair in params.form))


def session_mismatch(order, attempt, session: SessionObservation) -> str | None:
    params = CreateParams.model_validate(attempt["stripe_create_params"])
    bound = attempt["stripe_session_id"]
    if bound is not None and session.id != bound:
        return "conflicting_session"
    if (
        not session.id.startswith("cs_test_")
        or session.metadata.get("order_id") != str(order["id"])
        or session.metadata.get("attempt_id") != str(attempt["id"])
        or session.client_reference_id != str(order["id"])
        or session.mode != "payment"
        or session.expires_at != params.expires_at
    ):
        return "session_mismatch"
    if (
        session.amount_total != order["total_minor"] or params.amount_total != order["total_minor"]
        or session.currency != "myr"
    ):
        return "amount_mismatch"
    return None


def intent_mismatch(order, attempt, session: SessionObservation, intent: IntentObservation) -> bool:
    return (
        intent.id != session.payment_intent
        or intent.metadata.get("order_id") != str(order["id"])
        or intent.metadata.get("attempt_id") != str(attempt["id"])
        or intent.currency != "myr"
        or intent.amount != order["total_minor"]
    )


def evaluate(order, attempt, session: SessionObservation, intent: IntentObservation | None) -> Outcome:
    code = session_mismatch(order, attempt, session)
    if code:
        return Outcome("mismatch", code)
    if session.status == "open":
        return Outcome("open")
    if intent is not None and intent_mismatch(order, attempt, session, intent):
        return Outcome("mismatch", "intent_mismatch")
    if session.status == "complete":
        if session.payment_status != "paid":
            return Outcome("pending", "payment_unresolved")
        if intent is None:
            return Outcome("mismatch", "intent_missing")
        if intent.status == "succeeded" and intent.amount_received == order["total_minor"]:
            return Outcome("captured")
        if intent.status == "processing":
            return Outcome("pending", "payment_unresolved")
        return Outcome("mismatch", "intent_mismatch")
    if session.status == "expired":
        if session.payment_status == "paid":
            return Outcome("mismatch", "payment_contradiction")
        if session.payment_intent is None:
            return Outcome("closed_unpaid")
        if intent is None:
            return Outcome("mismatch", "intent_missing")
        if intent.status == "canceled" and intent.amount_received == 0:
            return Outcome("closed_unpaid")
        if intent.status == "succeeded" or intent.amount_received:
            return Outcome("mismatch", "payment_contradiction")
        return Outcome("pending", "payment_unresolved")
    return Outcome("mismatch", "unexpected_session_status")


def classify_session(session: SessionObservation, intent: IntentObservation | None) -> SessionMoney:
    """What a session that is not the attempt's binding shows about money, without adopting it.

    Used for every additional session that carries this order's metadata. Anything that suggests a payment
    counts as paid. Closed and unpaid needs an expired session and, when it has a PaymentIntent, that intent
    retrieved as canceled with nothing received.
    """
    if session.payment_status == "paid" or (
        intent is not None and (intent.amount_received > 0 or intent.status in PAYMENT_TAKEN)
    ):
        return "paid"
    if session.status == "open":
        return "open"
    if session.status == "expired" and (
        session.payment_intent is None
        or (intent is not None and intent.id == session.payment_intent and intent.status == "canceled")
    ):
        return "closed_unpaid"
    return "unresolved"
