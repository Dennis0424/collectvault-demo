"""Stripe Checkout sandbox adapter and webhook signature verification.

The adapter speaks to Stripe with a pinned API version, bounded timeouts and no automatic retries. Callers
decide when to retry: a create retry always reuses the attempt's deterministic idempotency key and frozen form.
Every provider object is checked for sandbox mode. Error values carry only sanitized codes.
"""

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, urlencode

import httpx

from app.config import validate_stripe_credentials

# Pinned for every request. An attempt also freezes the version it was created with.
STRIPE_API_VERSION = "2025-03-31.basil"
STRIPE_API_BASE = "https://api.stripe.com"
WEBHOOK_TOLERANCE_SECONDS = 300
MAX_WEBHOOK_BYTES = 256 * 1024
TIMEOUT = httpx.Timeout(10.0, connect=3.0)


class StripeError(Exception):
    """A provider call failed. `code` is a sanitized identifier, never a provider message."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ProviderAmbiguous(StripeError):
    """Timeout, transport failure, rate limit or provider error: the request may or may not have applied."""


class ProviderRejected(StripeError):
    """A definitive client error from Stripe, such as a missing resource or an idempotency mismatch."""


class LiveModeObject(StripeError):
    """Stripe returned a live-mode object. CollectVault never adopts it."""


class MalformedProviderObject(StripeError):
    """The provider response lacked a field required for verification."""


@dataclass(frozen=True)
class SessionObservation:
    id: str
    status: str
    payment_status: str
    mode: str
    amount_total: int | None
    currency: str | None
    client_reference_id: str | None
    metadata: dict[str, str]
    expires_at: int
    payment_intent: str | None
    url: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class IntentObservation:
    id: str
    status: str
    amount: int
    amount_received: int
    currency: str
    metadata: dict[str, str]


@dataclass(frozen=True)
class FrozenCreate:
    """Byte-stable inputs for one Checkout Session create, stored on the payment attempt."""

    api_version: str
    form: tuple[tuple[str, str], ...]

    def body(self) -> bytes:
        return urlencode(self.form).encode("ascii")


class StripeGateway(Protocol):
    def create_session(self, request: FrozenCreate, idempotency_key: str) -> SessionObservation: ...

    def retrieve_session(self, session_id: str) -> SessionObservation: ...

    def retrieve_payment_intent(self, intent_id: str) -> IntentObservation: ...

    def expire_session(self, session_id: str) -> SessionObservation: ...


def _text(data: dict, key: str, *, optional: bool = False) -> str | None:
    value = data.get(key)
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value:
        raise MalformedProviderObject("malformed_provider_object")
    return value


def _integer(data: dict, key: str, *, optional: bool = False) -> int | None:
    value = data.get(key)
    if value is None and optional:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise MalformedProviderObject("malformed_provider_object")
    return value


def _metadata(data: dict) -> dict[str, str]:
    value = data.get("metadata") or {}
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        raise MalformedProviderObject("malformed_provider_object")
    return dict(value)


def _sandbox(data: Any, expected: str) -> dict:
    if not isinstance(data, dict) or data.get("object") != expected:
        raise MalformedProviderObject("malformed_provider_object")
    if data.get("livemode") is not False:
        raise LiveModeObject("live_mode_object")
    return data


def parse_session(data: Any) -> SessionObservation:
    data = _sandbox(data, "checkout.session")
    intent = data.get("payment_intent")
    if isinstance(intent, dict):
        intent = intent.get("id")
    if intent is not None and not isinstance(intent, str):
        raise MalformedProviderObject("malformed_provider_object")
    return SessionObservation(
        id=_text(data, "id"), status=_text(data, "status"), payment_status=_text(data, "payment_status"),
        mode=_text(data, "mode"), amount_total=_integer(data, "amount_total", optional=True),
        currency=_text(data, "currency", optional=True),
        client_reference_id=_text(data, "client_reference_id", optional=True),
        metadata=_metadata(data), expires_at=_integer(data, "expires_at"), payment_intent=intent,
        url=_text(data, "url", optional=True),
    )


def parse_intent(data: Any) -> IntentObservation:
    data = _sandbox(data, "payment_intent")
    return IntentObservation(
        id=_text(data, "id"), status=_text(data, "status"), amount=_integer(data, "amount"),
        amount_received=_integer(data, "amount_received"), currency=_text(data, "currency"),
        metadata=_metadata(data),
    )


def provider_error(status_code: int, payload: Any) -> StripeError:
    """Classify a Stripe 4xx error response with a sanitized code.

    Stripe documents 409 Conflict as a request that conflicts with another request, for example one that is
    still executing under the same idempotency key (`idempotency_key_in_use`). Stripe does not save that result
    against the key and says to wait and retry with the same key and parameters, so the outcome is uncertain,
    not a rejection. Every other 4xx is a definitive rejection.
    """
    error = payload.get("error") if isinstance(payload, dict) else None
    code = None
    if isinstance(error, dict):
        code = error.get("code") or error.get("type")
    safe = code if isinstance(code, str) and code.replace("_", "").isalnum() and len(code) <= 60 else None
    if status_code == 409:
        return ProviderAmbiguous(f"stripe_{safe}" if safe else "provider_conflict")
    return ProviderRejected(f"stripe_{safe or 'request'}")


class StripeSandboxGateway:
    """Direct HTTPS client for the four Checkout calls the worker makes."""

    def __init__(self, secret_key: str, *, transport: httpx.BaseTransport | None = None):
        validate_stripe_credentials(secret_key, None)
        self._secret_key = secret_key
        self._http = httpx.Client(
            base_url=STRIPE_API_BASE, timeout=TIMEOUT, trust_env=False, follow_redirects=False,
            # One network attempt per call. The worker owns any retry and its schedule.
            transport=transport or httpx.HTTPTransport(retries=0),
        )

    def close(self):
        self._http.close()

    def _call(
        self, method: str, path: str, *, body: bytes | None = None, idempotency_key: str | None = None,
        api_version: str = STRIPE_API_VERSION,
    ) -> Any:
        headers = {"Authorization": f"Bearer {self._secret_key}", "Stripe-Version": api_version}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        try:
            response = self._http.request(method, path, content=body, headers=headers)
        except httpx.TimeoutException:
            raise ProviderAmbiguous("provider_timeout") from None
        except httpx.HTTPError:
            raise ProviderAmbiguous("provider_network") from None
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderAmbiguous("provider_unavailable")
        try:
            payload = response.json()
        except ValueError:
            raise ProviderAmbiguous("provider_unreadable") from None
        if response.status_code >= 400:
            raise provider_error(response.status_code, payload)
        return payload

    def create_session(self, request: FrozenCreate, idempotency_key: str) -> SessionObservation:
        return parse_session(self._call(
            "POST", "/v1/checkout/sessions", body=request.body(), idempotency_key=idempotency_key,
            api_version=request.api_version,
        ))

    def retrieve_session(self, session_id: str) -> SessionObservation:
        return parse_session(self._call("GET", f"/v1/checkout/sessions/{quote(session_id, safe='')}"))

    def retrieve_payment_intent(self, intent_id: str) -> IntentObservation:
        return parse_intent(self._call("GET", f"/v1/payment_intents/{quote(intent_id, safe='')}"))

    def expire_session(self, session_id: str) -> SessionObservation:
        return parse_session(self._call("POST", f"/v1/checkout/sessions/{quote(session_id, safe='')}/expire", body=b""))


class InvalidWebhook(Exception):
    """Signature, timestamp or envelope check failed. Nothing from the body is trusted."""


@dataclass(frozen=True)
class WebhookEvent:
    id: str
    type: str
    session: dict | None


RELEVANT_EVENTS = ("checkout.session.completed", "checkout.session.expired")


def sign_payload(payload: bytes, secret: str, timestamp: int) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify_webhook(payload: bytes, header: str | None, secret: str, *, now: float) -> WebhookEvent:
    """Verify Stripe's v1 signature over the exact raw body before parsing it."""
    if not header or len(payload) > MAX_WEBHOOK_BYTES:
        raise InvalidWebhook
    timestamp, signatures = None, []
    for item in header.split(","):
        key, _, value = item.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)
    if timestamp is None or not timestamp.isdigit() or not signatures:
        raise InvalidWebhook
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise InvalidWebhook
    if abs(now - int(timestamp)) > WEBHOOK_TOLERANCE_SECONDS:
        raise InvalidWebhook
    try:
        envelope = json.loads(payload)
    except ValueError:
        raise InvalidWebhook from None
    if (
        not isinstance(envelope, dict) or envelope.get("object") != "event"
        or not isinstance(envelope.get("id"), str) or not envelope["id"].startswith("evt_")
        or not isinstance(envelope.get("type"), str) or envelope.get("livemode") is not False
    ):
        raise InvalidWebhook
    if envelope["type"] not in RELEVANT_EVENTS:
        return WebhookEvent(envelope["id"], envelope["type"], None)
    data = envelope.get("data")
    session = data.get("object") if isinstance(data, dict) else None
    if (
        not isinstance(session, dict) or session.get("object") != "checkout.session"
        or session.get("livemode") is not False or not isinstance(session.get("id"), str)
    ):
        raise InvalidWebhook
    return WebhookEvent(envelope["id"], envelope["type"], session)
