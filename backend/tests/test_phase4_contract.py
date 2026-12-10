"""Phase 4 contract, Stripe adapter and evidence rules. No database, network or Stripe account is used."""

import json
import time
from dataclasses import replace
from urllib.parse import parse_qsl
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import LiveStripeKeyRefused, Settings, WorkerSettings
from app.integrations.stripe_gateway import (
    STRIPE_API_VERSION, InvalidWebhook, LiveModeObject, MalformedProviderObject, ProviderAmbiguous, ProviderRejected,
    StripeSandboxGateway, parse_intent, parse_session, sign_payload, verify_webhook,
)
from app.main import app, create_app
from app.modules.checkout.evidence import evaluate, frozen_request
from app.modules.checkout.models import ItemSnapshot, Totals
from app.modules.checkout.service import create_params
from test_auth import ISSUER, UNUSED_DB_URL, expect_error

SECRET = "whsec_synthetic_contract_secret"
SANDBOX_KEY = "sk_test_synthetic_contract_key"


def test_checkout_operations_and_phase5_boundary_are_documented():
    paths = app.openapi()["paths"]
    operations = {
        ("/api/v1/listings/{id}/quote", "get"): "getListingQuote",
        ("/api/v1/checkout", "post"): "reserveCheckout",
        ("/api/v1/orders/{id}", "get"): "getOrder",
        ("/api/v1/orders/{id}/checkout", "get"): "getOrderCheckout",
        ("/api/v1/orders/{id}/cancel", "post"): "cancelOrder",
        ("/api/v1/webhooks/stripe", "post"): "receiveStripeWebhook",
    }
    for (path, method), operation_id in operations.items():
        operation = paths[path][method]
        assert operation["operationId"] == operation_id
        expected_security = None if path.endswith("/webhooks/stripe") else [{"SupabaseBearer": []}]
        assert operation.get("security") == expected_security
        if operation_id in {"getListingQuote", "reserveCheckout", "getOrderCheckout", "cancelOrder"}:
            limited = operation["responses"]["429"]
            assert set(limited["headers"]) == {"Retry-After", "Cache-Control", "X-Request-ID"}
            assert limited["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}
    # Phase 5 added the order lists and shipment. Their contract is checked in test_phase5_contract.py.
    for later in ("/api/v1/orders", "/api/v1/seller/orders", "/api/v1/orders/{id}/ship"):
        assert later in paths

    reserve = paths["/api/v1/checkout"]["post"]
    (key,) = [parameter for parameter in reserve["parameters"] if parameter["in"] == "header"]
    assert key["name"] == "Idempotency-Key" and key["required"] and key["schema"]["format"] == "uuid"
    for status in ("200", "202"):
        response = reserve["responses"][status]
        assert response["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/OrderSummary"}
        assert set(response["headers"]) == {"Location", "Cache-Control", "X-Request-ID"}
    assert {"409", "503"} <= set(reserve["responses"])
    cancel = paths["/api/v1/orders/{id}/cancel"]["post"]["responses"]
    for status in ("200", "202"):
        assert cancel[status]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/OrderDetail"}

    webhook = paths["/api/v1/webhooks/stripe"]["post"]
    assert webhook["parameters"] == [
        {"name": "Stripe-Signature", "in": "header", "required": True, "schema": {"type": "string"}},
    ]
    assert set(webhook["responses"]) == {"204", "400", "500", "503"}
    assert "content" not in webhook["responses"]["204"]


def test_checkout_schemas_keep_addresses_private_and_urls_nullable():
    schemas = app.openapi()["components"]["schemas"]
    assert "shipping_address" not in schemas["OrderSummary"]["properties"]
    assert "shipping_address" in schemas["OrderDetail"]["required"]
    view = schemas["CheckoutView"]
    assert view["required"] == ["order_id", "order_status", "state", "checkout_url", "expires_at"]
    assert view["properties"]["checkout_url"]["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert schemas["CheckoutState"]["enum"] == ["preparing", "ready", "closing", "review", "closed"]
    address = schemas["ShippingAddress"]
    assert address["additionalProperties"] is False and address["properties"]["country"]["const"] == "MY"
    assert address["properties"]["postal_code"]["pattern"] == "^[0-9]{5}$"
    assert schemas["ReserveRequest"]["additionalProperties"] is False


def bare_settings(**changes) -> Settings:
    return replace(Settings(UNUSED_DB_URL, "http://127.0.0.1:54321", ISSUER, "test-public-key"), **changes)


def test_api_starts_without_stripe_and_refuses_live_or_malformed_credentials():
    with TestClient(create_app(bare_settings())) as client:
        assert client.get("/health/live").status_code == 200
        expect_error(client.post("/api/v1/webhooks/stripe", content=b"{}", headers={"Stripe-Signature": "t=1,v1=00"}),
                     503, "SERVICE_UNAVAILABLE")
        expect_error(client.post("/api/v1/checkout", json={}), 401, "UNAUTHENTICATED")
    for key, error in (
        ("sk_live_synthetic", LiveStripeKeyRefused), ("rk_live_synthetic", LiveStripeKeyRefused),
        ("pk_test_synthetic", ValueError),
    ):
        with pytest.raises(error), TestClient(create_app(bare_settings(stripe_secret_key=key))):
            pass
    with pytest.raises(ValueError), TestClient(create_app(bare_settings(stripe_webhook_secret="synthetic"))):
        pass


def test_environment_flags_and_worker_settings(monkeypatch):
    monkeypatch.setenv("COLLECTVAULT_DATABASE_URL", UNUSED_DB_URL)
    monkeypatch.setenv("COLLECTVAULT_SUPABASE_URL", "http://127.0.0.1:54321")
    monkeypatch.setenv("COLLECTVAULT_SUPABASE_PUBLIC_KEY", "test-public-key")
    for name in ("COLLECTVAULT_STRIPE_SECRET_KEY", "COLLECTVAULT_STRIPE_WEBHOOK_SECRET"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("COLLECTVAULT_CHECKOUT_PAUSED", "true")
    settings = Settings.from_env()
    assert settings.checkout_paused and not settings.checkout_configured
    assert settings.stripe_secret_key is None and settings.stripe_webhook_secret is None
    monkeypatch.setenv("COLLECTVAULT_CHECKOUT_PAUSED", "maybe")
    with pytest.raises(ValueError):
        Settings.from_env()
    with pytest.raises(ValueError):
        WorkerSettings.from_env()
    monkeypatch.setenv("COLLECTVAULT_STRIPE_SECRET_KEY", "sk_live_synthetic")
    with pytest.raises(LiveStripeKeyRefused):
        WorkerSettings.from_env()
    monkeypatch.setenv("COLLECTVAULT_STRIPE_SECRET_KEY", SANDBOX_KEY)
    assert SANDBOX_KEY not in repr(WorkerSettings.from_env())


def test_hosted_startup_requires_https_and_a_shared_cursor_secret(monkeypatch):
    settings = bare_settings(
        web_origin="https://web.example.test", supabase_url="https://auth.example.test",
        supabase_issuer="https://auth.example.test/auth/v1", hosted_sandbox=True,
    )
    monkeypatch.delenv("COLLECTVAULT_CURSOR_SECRET", raising=False)
    with pytest.raises(ValueError, match="COLLECTVAULT_CURSOR_SECRET"), TestClient(create_app(settings)):
        pass
    monkeypatch.setenv("COLLECTVAULT_CURSOR_SECRET", "x" * 32)
    for field, bad in (
        ("web_origin", "http://web.example.test"), ("web_origin", "https://web.example.test/path"),
        ("supabase_url", "http://auth.example.test"), ("supabase_issuer", "https://auth.example.test"),
    ):
        with pytest.raises(ValueError, match=field.upper()), TestClient(create_app(replace(settings, **{field: bad}))):
            pass
    with pytest.raises(LiveStripeKeyRefused), TestClient(create_app(replace(settings, stripe_secret_key="sk_live_test"))):
        pass
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/live").status_code == 200


# Stripe adapter --------------------------------------------------------------------------------------------------


def attempt_row():
    order_id, attempt_id = uuid4(), uuid4()
    item = ItemSnapshot(variant_id=uuid4(), set_name="Synthetic Set", card_name="Synthetic Card",
                        collector_number="001", language="en", finish="holo", condition="NM")
    params = create_params(order_id, attempt_id, item, Totals.for_price(1250), int(time.time()) + 2700,
                           "http://127.0.0.1:3000")
    order = {"id": order_id, "total_minor": 2050}
    attempt = {"id": attempt_id, "stripe_session_id": None, "stripe_create_params": params.model_dump(mode="json")}
    return order, attempt, params


def session_data(order, attempt, params, **changes):
    return {
        "id": "cs_test_synthetic", "object": "checkout.session", "livemode": False, "status": "open",
        "payment_status": "unpaid", "mode": "payment", "amount_total": 2050, "currency": "myr",
        "client_reference_id": str(order["id"]),
        "metadata": {"order_id": str(order["id"]), "attempt_id": str(attempt["id"])},
        "expires_at": params.expires_at, "payment_intent": None, "url": "https://checkout.stripe.test/synthetic",
    } | changes


def intent_data(order, attempt, **changes):
    return {
        "id": "pi_synthetic", "object": "payment_intent", "livemode": False, "status": "succeeded",
        "amount": 2050, "amount_received": 2050, "currency": "myr",
        "metadata": {"order_id": str(order["id"]), "attempt_id": str(attempt["id"])},
    } | changes


def test_create_sends_the_frozen_request_with_pinned_version_and_key():
    order, attempt, params = attempt_row()
    seen = []

    def reply(request):
        seen.append(request)
        return httpx.Response(200, json=session_data(order, attempt, params))

    gateway = StripeSandboxGateway(SANDBOX_KEY, transport=httpx.MockTransport(reply))
    request = frozen_request(attempt)
    observed = gateway.create_session(request, f"collectvault-checkout-{attempt['id']}")
    gateway.create_session(request, f"collectvault-checkout-{attempt['id']}")
    assert observed.id == "cs_test_synthetic" and observed.status == "open" and "url" not in repr(observed)
    first, second = seen
    assert first.method == "POST" and first.url.path == "/v1/checkout/sessions"
    assert first.url.host == "api.stripe.com" and first.url.scheme == "https"
    assert first.headers["Stripe-Version"] == STRIPE_API_VERSION
    assert first.headers["Idempotency-Key"] == f"collectvault-checkout-{attempt['id']}"
    assert first.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert first.content == second.content == request.body()
    form = parse_qsl(first.content.decode(), keep_blank_values=True)
    assert form == [tuple(pair) for pair in params.form]
    values = dict(form)
    assert values["metadata[order_id]"] == values["client_reference_id"] == str(order["id"])
    assert values["line_items[0][price_data][unit_amount]"] == "1250"
    assert values["line_items[1][price_data][unit_amount]"] == "800"
    assert values["payment_method_types[0]"] == "card" and values["allow_promotion_codes"] == "false"
    assert values["success_url"] == values["cancel_url"] == f"http://127.0.0.1:3000/orders/{order['id']}"


@pytest.mark.parametrize(("status", "body", "error", "code"), [
    (500, {"error": {"type": "api_error"}}, ProviderAmbiguous, "provider_unavailable"),
    (429, {"error": {"type": "rate_limit_error"}}, ProviderAmbiguous, "provider_unavailable"),
    (404, {"error": {"code": "resource_missing", "message": "No such session: cs_test_x"}}, ProviderRejected,
     "stripe_resource_missing"),
    (400, {"error": {"type": "idempotency_error", "message": "Keys for idempotent requests..."}}, ProviderRejected,
     "stripe_idempotency_error"),
    (400, {"error": {"code": "weird code with spaces"}}, ProviderRejected, "stripe_request"),
])
def test_provider_errors_map_to_sanitized_codes_with_one_attempt(status, body, error, code):
    calls = []

    def reply(request):
        calls.append(request)
        return httpx.Response(status, json=body)

    gateway = StripeSandboxGateway(SANDBOX_KEY, transport=httpx.MockTransport(reply))
    with pytest.raises(error) as raised:
        gateway.retrieve_session("cs_test_synthetic")
    assert raised.value.code == code and len(calls) == 1
    assert "No such" not in str(raised.value) and "message" not in str(raised.value)


def test_timeouts_live_mode_and_malformed_objects():
    def timeout(request):
        raise httpx.ReadTimeout("synthetic", request=request)

    with pytest.raises(ProviderAmbiguous) as raised:
        StripeSandboxGateway(SANDBOX_KEY, transport=httpx.MockTransport(timeout)).retrieve_session("cs_test_x")
    assert raised.value.code == "provider_timeout"
    order, attempt, params = attempt_row()
    with pytest.raises(LiveModeObject):
        parse_session(session_data(order, attempt, params, livemode=True))
    with pytest.raises(LiveModeObject):
        parse_intent(intent_data(order, attempt, livemode=None))
    with pytest.raises(MalformedProviderObject):
        parse_session(session_data(order, attempt, params, expires_at="soon"))
    with pytest.raises(MalformedProviderObject):
        parse_session({"object": "payment_intent", "livemode": False})
    with pytest.raises(LiveStripeKeyRefused):
        StripeSandboxGateway("sk_live_synthetic")


# Webhook signatures ------------------------------------------------------------------------------------------------


def event_payload(**changes) -> bytes:
    order, attempt, params = attempt_row()
    return json.dumps({
        "id": "evt_synthetic", "object": "event", "type": "checkout.session.completed", "livemode": False,
        "data": {"object": session_data(order, attempt, params)},
    } | changes).encode()


def test_webhook_signature_tolerance_and_envelope():
    payload, now = event_payload(), int(time.time())
    event = verify_webhook(payload, sign_payload(payload, SECRET, now), SECRET, now=now)
    assert event.id == "evt_synthetic" and event.session["id"] == "cs_test_synthetic"
    rotated = f"t={now},v1={'0' * 64}," + sign_payload(payload, SECRET, now).split(",")[1]
    assert verify_webhook(payload, rotated, SECRET, now=now).id == "evt_synthetic"
    other = event_payload(type="customer.created", data={"object": {"object": "customer"}})
    assert verify_webhook(other, sign_payload(other, SECRET, now), SECRET, now=now).session is None
    for header, body, clock in (
        (sign_payload(payload, "whsec_other", now), payload, now),
        (sign_payload(payload, SECRET, now), payload + b"\n", now),
        (sign_payload(payload, SECRET, now - 301), payload, now),
        (sign_payload(payload, SECRET, now), payload, now + 301),
        (f"t={now}", payload, now),
        ("v1=" + "0" * 64, payload, now),
        (None, payload, now),
    ):
        with pytest.raises(InvalidWebhook):
            verify_webhook(body, header, SECRET, now=clock)
    for envelope in (
        event_payload(livemode=True), event_payload(object="list"), event_payload(id="ev_wrong"),
        event_payload(data={"object": {"object": "checkout.session", "livemode": True, "id": "cs_test_x"}}),
        event_payload(data={"object": "not an object"}), b"[]",
    ):
        with pytest.raises(InvalidWebhook):
            verify_webhook(envelope, sign_payload(envelope, SECRET, now), SECRET, now=now)


# Evidence ------------------------------------------------------------------------------------------------------------


def observe(order, attempt, params, session_changes=None, intent_changes=None, *, with_intent=True):
    session = parse_session(session_data(order, attempt, params, **(session_changes or {})))
    intent = parse_intent(intent_data(order, attempt, **(intent_changes or {}))) if with_intent else None
    return evaluate(order, attempt, session, intent)


@pytest.mark.parametrize(("session", "intent", "with_intent", "expected"), [
    ({}, None, False, ("open", None)),
    ({"status": "complete", "payment_status": "paid", "payment_intent": "pi_synthetic"}, {}, True, ("captured", None)),
    ({"status": "expired", "payment_intent": None}, None, False, ("closed_unpaid", None)),
    ({"status": "expired", "payment_intent": "pi_synthetic"}, {"status": "canceled", "amount_received": 0}, True,
     ("closed_unpaid", None)),
    ({"status": "complete", "payment_status": "unpaid", "payment_intent": "pi_synthetic"},
     {"status": "processing", "amount_received": 0}, True, ("pending", "payment_unresolved")),
    ({"status": "complete", "payment_status": "paid", "payment_intent": "pi_synthetic"}, None, False,
     ("mismatch", "intent_missing")),
    ({"status": "complete", "payment_status": "paid", "payment_intent": "pi_synthetic"}, {"amount_received": 100}, True,
     ("mismatch", "intent_mismatch")),
    ({"status": "complete", "payment_status": "paid", "payment_intent": "pi_other"}, {}, True,
     ("mismatch", "intent_mismatch")),
    ({"status": "expired", "payment_status": "paid", "payment_intent": "pi_synthetic"}, {}, True,
     ("mismatch", "payment_contradiction")),
    ({"status": "expired", "payment_intent": "pi_synthetic"}, {"status": "canceled", "amount_received": 50}, True,
     ("mismatch", "payment_contradiction")),
    ({"amount_total": 2051}, None, False, ("mismatch", "amount_mismatch")),
    ({"currency": "usd"}, None, False, ("mismatch", "amount_mismatch")),
    ({"mode": "subscription"}, None, False, ("mismatch", "session_mismatch")),
    ({"expires_at": 1}, None, False, ("mismatch", "session_mismatch")),
    ({"client_reference_id": "other"}, None, False, ("mismatch", "session_mismatch")),
    ({"id": "cs_other_synthetic"}, None, False, ("mismatch", "session_mismatch")),
    ({"status": "unknown"}, None, False, ("mismatch", "unexpected_session_status")),
])
def test_evidence_rules(session, intent, with_intent, expected):
    order, attempt, params = attempt_row()
    result = observe(order, attempt, params, session, intent, with_intent=with_intent)
    assert (result.kind, result.code) == expected


def test_a_different_session_than_the_bound_one_conflicts():
    order, attempt, params = attempt_row()
    bound = attempt | {"stripe_session_id": "cs_test_bound"}
    session = parse_session(session_data(order, bound, params))
    assert evaluate(order, bound, session, None).code == "conflicting_session"
