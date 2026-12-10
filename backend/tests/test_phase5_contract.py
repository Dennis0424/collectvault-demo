"""Phase 5 contract: order lists, shipment, the Stripe 409 classification and session evidence. Offline.

No database, network or Stripe account is used. Stripe replies come from an in-memory transport.
Names that are new in Phase 5 are imported inside the tests, so each test reports on its own against older code.
"""

import threading
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.integrations.stripe_gateway import (
    FrozenCreate, ProviderAmbiguous, ProviderRejected, StripeSandboxGateway, parse_intent, parse_session,
)
from app.main import app, create_app
from stripe_standin import StripeStandIn, gate
from test_auth import expect_error
from test_phase4_contract import SANDBOX_KEY, attempt_row, bare_settings, intent_data, session_data

BEARER = [{"SupabaseBearer": []}]


def test_order_lists_and_shipment_are_documented():
    document = app.openapi()
    paths, schemas = document["paths"], document["components"]["schemas"]
    expected = {
        ("/api/v1/orders", "get"): "listOrders",
        ("/api/v1/seller/orders", "get"): "listSellerOrders",
        ("/api/v1/orders/{id}/ship", "post"): "shipOrder",
    }
    for (path, method), operation_id in expected.items():
        operation = paths[path][method]
        assert operation["operationId"] == operation_id and operation["security"] == BEARER
        assert operation["responses"]["200"]["headers"]["Cache-Control"]["schema"]["enum"] == ["no-store"]
    for path in ("/api/v1/orders", "/api/v1/seller/orders"):
        operation = paths[path]["get"]
        assert set(operation["responses"]) == {"200", "400", "401", "403", "422", "500", "503"}
        assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/Page_OrderSummary_",
        }
        parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
        assert set(parameters) == {"limit", "cursor"}
        assert parameters["limit"]["schema"]["minimum"] == 1 and parameters["limit"]["schema"]["maximum"] == 50
    page = schemas["Page_OrderSummary_"]
    assert page["properties"]["items"]["items"] == {"$ref": "#/components/schemas/OrderSummary"}
    assert set(page["required"]) == {"items", "next_cursor"}
    summary = schemas["OrderSummary"]["properties"]
    for private in ("shipping_address", "tracking_reference", "shipped_at", "cancel_requested"):
        assert private not in summary

    ship = paths["/api/v1/orders/{id}/ship"]["post"]
    assert set(ship["responses"]) == {"200", "401", "403", "404", "409", "422", "500", "503"}
    assert ship["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/OrderDetail",
    }
    assert ship["requestBody"]["required"] is True
    assert ship["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ShipRequest"}
    request = schemas["ShipRequest"]
    assert request["additionalProperties"] is False and "required" not in request
    reference = request["properties"]["tracking_reference"]
    assert reference["type"] == "string" and reference["minLength"] == 1 and reference["maxLength"] == 80
    assert "default" not in reference and "anyOf" not in reference
    detail = schemas["OrderDetail"]["properties"]
    assert detail["tracking_reference"]["anyOf"] == [{"type": "string"}, {"type": "null"}]


@pytest.mark.parametrize(("body", "expected"), [
    ({}, None),
    ({"tracking_reference": "DEMO-0001"}, "DEMO-0001"),
    ({"tracking_reference": "  DEMO 0001\t"}, "DEMO 0001"),
    ({"tracking_reference": "x" * 80}, "x" * 80),
    ({"tracking_reference": " " + "x" * 80 + " "}, "x" * 80),
])
def test_ship_request_trims_an_optional_reference(body, expected):
    from app.modules.checkout.models import ShipRequest

    assert ShipRequest.model_validate(body).tracking_reference == expected


@pytest.mark.parametrize("body", [
    {"tracking_reference": ""}, {"tracking_reference": "   "}, {"tracking_reference": "x" * 81},
    {"tracking_reference": None}, {"tracking_reference": 12345}, {"tracking_reference": "DEMO\n1"},
    {"tracking_reference": "DEMO-1", "carrier": "synthetic"},
])
def test_ship_request_rejects_empty_long_null_or_unknown_input(body):
    from app.modules.checkout.models import ShipRequest

    with pytest.raises(ValidationError):
        ShipRequest.model_validate(body)


def test_new_routes_require_a_member():
    order_id = uuid4()
    with TestClient(create_app(bare_settings())) as client:
        for response in (
            client.get("/api/v1/orders"),
            client.get("/api/v1/seller/orders"),
            client.post(f"/api/v1/orders/{order_id}/ship", json={}),
        ):
            expect_error(response, 401, "UNAUTHENTICATED")


# Finding N2: Stripe's reply to a same-key create that is still executing ------------------------------------------


def reply_with(status, body, calls):
    def reply(request):
        calls.append(request)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(reply)


@pytest.mark.parametrize(("body", "code"), [
    ({"error": {"code": "idempotency_key_in_use", "type": "invalid_request_error",
                "message": "There is currently another in-progress request using this key."}},
     "stripe_idempotency_key_in_use"),
    ({"error": {"type": "idempotency_error"}}, "stripe_idempotency_error"),
    ({"error": {}}, "provider_conflict"),
    ({"error": {"code": "not a safe code"}}, "provider_conflict"),
])
def test_a_409_conflict_is_uncertain_and_never_a_rejection(body, code):
    order, attempt, params = attempt_row()
    calls = []
    gateway = StripeSandboxGateway(SANDBOX_KEY, transport=reply_with(409, body, calls))
    request = FrozenCreate(params.api_version, tuple(tuple(pair) for pair in params.form))
    with pytest.raises(ProviderAmbiguous) as raised:
        gateway.create_session(request, f"collectvault-checkout-{attempt['id']}")
    assert raised.value.code == code and len(calls) == 1  # one network attempt; the worker owns the retry
    assert "in-progress request" not in str(raised.value)


def test_parameter_mismatch_on_a_reused_key_is_still_a_rejection():
    calls = []
    gateway = StripeSandboxGateway(SANDBOX_KEY, transport=reply_with(
        400, {"error": {"type": "idempotency_error", "message": "Keys for idempotent requests..."}}, calls,
    ))
    with pytest.raises(ProviderRejected) as raised:
        gateway.retrieve_session("cs_test_synthetic")
    assert raised.value.code == "stripe_idempotency_error"


def test_stand_in_answers_a_concurrent_same_key_create_through_the_adapter():
    order, attempt, params = attempt_row()
    stripe = StripeStandIn()
    request = FrozenCreate(params.api_version, tuple(tuple(pair) for pair in params.form))
    key = f"collectvault-checkout-{attempt['id']}"
    wait, entered, release = gate()
    stripe.inject("create", ("in_progress", wait))
    results = {}
    first = threading.Thread(target=lambda: results.setdefault("first", stripe.create_session(request, key)))
    first.start()
    try:
        assert entered.wait(5)
        with pytest.raises(ProviderAmbiguous) as raised:
            stripe.create_session(request, key)
        assert raised.value.code == "stripe_idempotency_key_in_use" and stripe.in_progress_replies == 1
    finally:
        release.set()
        first.join(10)
    assert results["first"].status == "open" and len(stripe.sessions) == 1
    assert stripe.create_session(request, key).id == results["first"].id  # a later retry replays the result


# Finding N1: what an additional session shows about money ---------------------------------------------------------------


def money(session_changes=None, intent_changes=None, *, with_intent=True):
    from app.modules.checkout.evidence import classify_session

    order, attempt, params = attempt_row()
    session = parse_session(session_data(order, attempt, params, **(session_changes or {})))
    intent = parse_intent(intent_data(order, attempt, **(intent_changes or {}))) if with_intent else None
    return classify_session(session, intent)


@pytest.mark.parametrize(("session", "intent", "with_intent", "expected"), [
    ({}, None, False, "open"),
    ({"status": "complete", "payment_status": "paid", "payment_intent": "pi_synthetic"}, {}, True, "paid"),
    ({"status": "expired", "payment_intent": None}, None, False, "closed_unpaid"),
    ({"status": "expired", "payment_intent": "pi_synthetic"}, {"status": "canceled", "amount_received": 0}, True,
     "closed_unpaid"),
    ({"status": "expired", "payment_intent": "pi_synthetic"}, {"status": "canceled", "amount_received": 10}, True,
     "paid"),
    ({"status": "expired", "payment_intent": "pi_synthetic"}, None, False, "unresolved"),
    ({"status": "expired", "payment_intent": "pi_other"}, {"status": "canceled", "amount_received": 0}, True,
     "unresolved"),
    ({"status": "expired", "payment_intent": "pi_synthetic"}, {"status": "requires_payment_method",
                                                               "amount_received": 0}, True, "unresolved"),
    ({"status": "complete", "payment_status": "unpaid", "payment_intent": "pi_synthetic"},
     {"status": "processing", "amount_received": 0}, True, "paid"),
    ({"status": "expired", "payment_status": "paid"}, None, False, "paid"),
    # Identity does not matter for an additional session: a different amount still counts by its money state.
    ({"status": "expired", "amount_total": 1, "payment_intent": None}, None, False, "closed_unpaid"),
])
def test_additional_session_money_states(session, intent, with_intent, expected):
    assert money(session, intent, with_intent=with_intent) == expected


def test_sticky_review_codes_only_escalate():
    from app.modules.checkout.evidence import STICKY_RANK

    assert STICKY_RANK["conflicting_session"] < STICKY_RANK["stray_session_paid"] < STICKY_RANK["terminal_contradiction"]


# PATCH /me: a member's own display name -----------------------------------------------------------------------------


def test_account_name_change_is_documented():
    document = app.openapi()
    me, schemas = document["paths"]["/api/v1/me"], document["components"]["schemas"]
    operation = me["patch"]
    assert operation["operationId"] == "updateMe" and operation["security"] == BEARER
    assert set(operation["responses"]) == {"200", "401", "403", "422", "500", "503"}
    assert operation["responses"]["200"]["headers"]["Cache-Control"]["schema"]["enum"] == ["no-store"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Account",
    }
    assert operation["requestBody"]["required"] is True
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AccountUpdate",
    }
    body = schemas["AccountUpdate"]
    assert body["additionalProperties"] is False and body["required"] == ["display_name"]
    assert set(body["properties"]) == {"display_name"}
    name = body["properties"]["display_name"]
    assert name["type"] == "string" and name["minLength"] == 1 and name["maxLength"] == 60
    assert set(schemas["Account"]["properties"]) == {"id", "display_name", "is_moderator"}
    assert me["get"]["operationId"] == "getMe"


@pytest.mark.parametrize(("sent", "stored"), [
    ("A", "A"), ("  Demo Collector\t", "Demo Collector"), ("N" * 60, "N" * 60), (f" {'N' * 60} ", "N" * 60),
    ("名" * 60, "名" * 60),
])
def test_account_update_trims_a_name_of_1_to_60_characters(sent, stored):
    from app.modules.accounts.service import AccountUpdate

    assert AccountUpdate.model_validate({"display_name": sent}).display_name == stored


@pytest.mark.parametrize("body", [
    {}, {"display_name": ""}, {"display_name": "   "}, {"display_name": "N" * 61}, {"display_name": "名" * 61},
    {"display_name": None}, {"display_name": 1}, {"display_name": "Line\nbreak"}, {"display_name": "Delete\x7f"},
    {"display_name": "Valid", "is_moderator": True}, {"display_name": "Valid", "status": "active"},
    {"display_name": "Valid", "id": "00000000-0000-4000-8000-000000000000"},
])
def test_account_update_refuses_bad_names_and_every_other_field(body):
    from app.modules.accounts.service import AccountUpdate

    with pytest.raises(ValidationError):
        AccountUpdate.model_validate(body)


def test_guest_cannot_change_a_name_even_with_a_bad_body():
    with TestClient(create_app(bare_settings())) as client:
        for response in (
            client.patch("/api/v1/me", json={"display_name": "Guest"}),
            client.patch("/api/v1/me", json={"is_moderator": True}),
            client.patch("/api/v1/me"),
        ):
            expect_error(response, 401, "UNAUTHENTICATED")
            assert response.headers["www-authenticate"] == "Bearer"
