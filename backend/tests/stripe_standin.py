"""Deterministic Stripe Checkout stand-in for tests. It implements the StripeGateway interface in memory.

It mimics the Stripe behaviors the reconciliation relies on: idempotent creation by key with a parameter check,
lazily created PaymentIntents, declines that leave the session open, expiry that cancels an unpaid intent,
and expire calls rejected for a non-open session. Faults and barriers can be injected per operation.

A create can also be held "in progress" at Stripe. Another create with the same key then gets Stripe's HTTP 409
with code `idempotency_key_in_use`, as documented at https://docs.stripe.com/error-codes and
https://docs.stripe.com/error-low-level. That reply is classified by the real adapter's response handling, so
the stand-in raises exactly what production code would raise for it.
Nothing here reaches a network. Evidence produced with it is stand-in evidence, not sandbox evidence.
"""

import itertools
import secrets
import threading
from collections import defaultdict, deque
from collections.abc import Callable
from urllib.parse import parse_qsl

import httpx

from app.integrations.stripe_gateway import (
    FrozenCreate, ProviderAmbiguous, ProviderRejected, StripeError, StripeSandboxGateway, parse_intent, parse_session,
)

IN_PROGRESS = {"error": {
    "code": "idempotency_key_in_use", "type": "invalid_request_error", "message": "Synthetic in-progress reply.",
}}


def wire_error(status: int, payload: dict) -> StripeError:
    """Classify a Stripe HTTP error through the real adapter, over an in-memory transport with no network."""
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=payload))
    adapter = StripeSandboxGateway(f"sk_test_{secrets.token_hex(12)}", transport=transport)
    try:
        adapter.retrieve_session("cs_test_wire")
    except StripeError as error:
        return error
    finally:
        adapter.close()
    raise AssertionError("The adapter accepted an error response.")


class SimulatedCrash(BaseException):
    """Stops a worker mid-job without completing its lease, like a killed process."""


class StripeStandIn:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions: dict[str, dict] = {}
        self.intents: dict[str, dict] = {}
        self.keys: dict[str, tuple[bytes, str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.create_bodies: list[tuple[str, str, bytes]] = []
        self.faults: dict[str, deque] = defaultdict(deque)
        self.running: set[str] = set()  # idempotency keys whose create Stripe is still executing
        self.in_progress_replies = 0
        self.numbers = itertools.count(1)
        # A per-instance prefix keeps provider IDs unique across tests sharing one database.
        self.prefix = secrets.token_hex(5)

    # Fault injection -------------------------------------------------------------------------------------

    def inject(self, operation: str, *faults):
        """Queue faults for the next calls of an operation.

        A fault is `"timeout_before"`, `"timeout_after"`, `"crash_before"`, `"crash_after"`, `"reject:<code>"`,
        a callable run before the call applies (for barriers) or `("after", callable)` run after the call
        applied and before its observation returns (to change provider state behind a stale reply).
        For `create` only, `("in_progress", callable)` means Stripe has received the request and is still
        executing it while the callable runs: a concurrent create with the same key gets the 409 in-progress reply.
        """
        self.faults[operation].extend(faults)

    def _fault(self, operation: str):
        with self.lock:
            return self.faults[operation].popleft() if self.faults[operation] else None

    def _before(self, fault):
        if callable(fault):
            fault()
        elif fault == "timeout_before":
            raise ProviderAmbiguous("provider_timeout")
        elif fault == "crash_before":
            raise SimulatedCrash("before provider call")
        elif isinstance(fault, str) and fault.startswith("reject:"):
            raise ProviderRejected(f"stripe_{fault.removeprefix('reject:')}")

    @staticmethod
    def _after(fault):
        if isinstance(fault, tuple) and fault[0] == "after":
            fault[1]()
        elif fault == "timeout_after":
            raise ProviderAmbiguous("provider_timeout")
        if fault == "crash_after":
            raise SimulatedCrash("after provider call")

    # Gateway interface -------------------------------------------------------------------------------------

    def create_session(self, request: FrozenCreate, idempotency_key: str):
        body = request.body()
        self.calls.append(("create", idempotency_key))
        self.create_bodies.append((idempotency_key, request.api_version, body))
        fault = self._fault("create")
        holding = isinstance(fault, tuple) and fault[0] == "in_progress"
        with self.lock:
            if idempotency_key in self.running:
                self.in_progress_replies += 1
                raise wire_error(409, IN_PROGRESS)
            if holding:
                self.running.add(idempotency_key)
        try:
            if holding:
                fault[1]()
            else:
                self._before(fault)
            session_id = self._apply_create(body, idempotency_key)
        finally:
            if holding:
                with self.lock:
                    self.running.discard(idempotency_key)
        if not holding:
            self._after(fault)
        return self._observe(session_id)

    def _apply_create(self, body: bytes, idempotency_key: str) -> str:
        with self.lock:
            if idempotency_key in self.keys:
                stored, session_id = self.keys[idempotency_key]
                if stored != body:
                    raise ProviderRejected("stripe_idempotency_error")
            else:
                form = dict(parse_qsl(body.decode(), keep_blank_values=True))
                session_id = f"cs_test_{self.prefix}{next(self.numbers):04d}"
                amount = sum(
                    int(form[f"line_items[{index}][price_data][unit_amount]"]) * int(form[f"line_items[{index}][quantity]"])
                    for index in range(2)
                )
                self.sessions[session_id] = {
                    "id": session_id, "object": "checkout.session", "livemode": False, "status": "open",
                    "payment_status": "unpaid", "mode": form["mode"], "amount_total": amount,
                    "currency": form["line_items[0][price_data][currency]"],
                    "client_reference_id": form["client_reference_id"],
                    "metadata": {"order_id": form["metadata[order_id]"], "attempt_id": form["metadata[attempt_id]"]},
                    "intent_metadata": {
                        "order_id": form["payment_intent_data[metadata][order_id]"],
                        "attempt_id": form["payment_intent_data[metadata][attempt_id]"],
                    },
                    "expires_at": int(form["expires_at"]), "payment_intent": None,
                    "url": f"https://stripe.test/pay/{session_id}",
                }
                self.keys[idempotency_key] = (body, session_id)
        return session_id

    def retrieve_session(self, session_id: str):
        self.calls.append(("retrieve", session_id))
        fault = self._fault("retrieve")
        self._before(fault)
        with self.lock:
            if session_id not in self.sessions:
                raise ProviderRejected("stripe_resource_missing")
            result = self._observe(session_id)
        self._after(fault)
        return result

    def retrieve_payment_intent(self, intent_id: str):
        self.calls.append(("retrieve_intent", intent_id))
        fault = self._fault("retrieve_intent")
        self._before(fault)
        with self.lock:
            if intent_id not in self.intents:
                raise ProviderRejected("stripe_resource_missing")
            result = parse_intent(dict(self.intents[intent_id]))
        self._after(fault)
        return result

    def expire_session(self, session_id: str):
        self.calls.append(("expire", session_id))
        fault = self._fault("expire")
        self._before(fault)
        with self.lock:
            session = self.sessions.get(session_id)
            if session is None:
                raise ProviderRejected("stripe_resource_missing")
            if session["status"] != "open":
                raise ProviderRejected("stripe_checkout_session_not_open")
            self._expire(session)
            result = self._observe(session_id)
        self._after(fault)
        return result

    # Buyer and provider actions ------------------------------------------------------------------------------

    def _observe(self, session_id: str):
        data = {key: value for key, value in self.sessions[session_id].items() if key != "intent_metadata"}
        if data["status"] != "open":
            data["url"] = None
        return parse_session(data)

    def _intent(self, session: dict, status: str, received: int) -> dict:
        intent_id = session["payment_intent"] or f"pi_{self.prefix}{next(self.numbers):04d}"
        session["payment_intent"] = intent_id
        self.intents[intent_id] = {
            "id": intent_id, "object": "payment_intent", "livemode": False, "status": status,
            "amount": session["amount_total"], "amount_received": received, "currency": session["currency"],
            "metadata": dict(session["intent_metadata"]),
        }
        return self.intents[intent_id]

    def _expire(self, session: dict):
        session["status"] = "expired"
        if session["payment_intent"]:
            intent = self.intents[session["payment_intent"]]
            if intent["status"] != "succeeded":
                intent["status"] = "canceled"

    def decline(self, session_id: str):
        """A declined card: the intent needs a new payment method and the session stays open."""
        with self.lock:
            self._intent(self.sessions[session_id], "requires_payment_method", 0)

    def pay(self, session_id: str):
        with self.lock:
            session = self.sessions[session_id]
            assert session["status"] == "open"
            self._intent(session, "succeeded", session["amount_total"])
            session["status"], session["payment_status"] = "complete", "paid"

    def expire_now(self, session_id: str):
        """Stripe closes the session at its deadline."""
        with self.lock:
            self._expire(self.sessions[session_id])

    def tamper(self, session_id: str, *, intent: dict | None = None, **fields):
        """Corrupt provider evidence for negative tests."""
        with self.lock:
            self.sessions[session_id].update(fields)
            if intent:
                self.intents[self.sessions[session_id]["payment_intent"]].update(intent)

    def event(self, session_id: str, type: str, event_id: str | None = None, **envelope) -> dict:
        with self.lock:
            session = {key: value for key, value in self.sessions[session_id].items() if key != "intent_metadata"}
        return {
            "id": event_id or f"evt_{self.prefix}{next(self.numbers):04d}", "object": "event", "type": type,
            "livemode": False, "api_version": "2025-03-31.basil", "created": 0,
            "data": {"object": session}, **envelope,
        }

    def count(self, operation: str) -> int:
        return sum(1 for name, _ in self.calls if name == operation)


def gate() -> tuple[Callable[[], None], threading.Event, threading.Event]:
    """Return a fault callable that signals entry and waits for release, plus both events."""
    entered, release = threading.Event(), threading.Event()

    def wait():
        entered.set()
        if not release.wait(15):
            raise RuntimeError("Synthetic provider gate timed out")

    return wait, entered, release
