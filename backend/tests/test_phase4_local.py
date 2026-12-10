"""Phase 4 checkout and reconciliation on disposable PostgreSQL with local Auth.

Stripe is replaced by the deterministic stand-in in tests/stripe_standin.py, which only tests can reach.
Every provider outcome here is stand-in evidence. The real sandbox scenarios run separately at integration.
Races use independent database sessions: one holds the listing row lock while the competing requests queue.
"""

import json
import os
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Barrier
from urllib.parse import parse_qsl
from uuid import UUID, uuid1, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import LiveStripeKeyRefused, Settings
from app.db import postgres_engine
from app.integrations.stripe_gateway import (
    MAX_WEBHOOK_BYTES, STRIPE_API_VERSION, FrozenCreate, LiveModeObject, sign_payload,
)
from app.main import create_app
from app.modules.checkout.reconcile import apply_observation, lock_aggregate, operator_reconcile, transact
from app.modules.payments import jobs
from app.worker import CheckoutWorker
from stripe_standin import SimulatedCrash, StripeStandIn, gate
from test_auth import UNUSED_DB_URL, expect_error
from test_local import AUTH_URL, verified_member
from test_phase3_local import image_bytes

pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_PHASE4") != "1",
    reason="requires a disposable Phase 4 stack: local Auth and PostgreSQL migrated to head",
)
BACKEND = Path(__file__).resolve().parents[1]
CHECKOUT = "/api/v1/checkout"
WEBHOOK = "/api/v1/webhooks/stripe"
ADDRESS = {
    "recipient_name": "Synthetic Buyer", "line1": "1 Test Lane", "line2": None, "city": "Test City",
    "state": "Selangor", "postal_code": "40000", "country": "MY",
}
LEASE = 2  # seconds held by a worker that is about to die
OUTCOME = ("status", "closed_reason", "attempt", "session_id", "intent_id", "review_code", "hold", "listing",
           "listing_version")


@dataclass(frozen=True)
class Member:
    id: UUID
    headers: dict


@pytest.fixture(scope="module")
def settings():
    config = Settings.from_env()
    assert config.supabase_url == AUTH_URL
    # Synthetic sandbox-shaped values generated per run. Only the stand-in and the local API ever see them.
    return replace(
        config, stripe_secret_key=f"sk_test_{secrets.token_hex(12)}",
        stripe_webhook_secret=f"whsec_{secrets.token_hex(16)}", checkout_paused=False,
    )


@pytest.fixture(scope="module")
def migrator():
    engine = postgres_engine(os.environ["COLLECTVAULT_MIGRATION_DATABASE_URL"])
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def runtime(settings):
    engine = postgres_engine(settings.database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def members(settings, migrator):
    people = {}
    with TestClient(create_app(settings)) as api, httpx.Client(timeout=5, trust_env=False) as http:
        for role in ("seller", "buyer", "rival", "moderator"):
            subject, token = verified_member(http, settings.supabase_public_key)
            headers = {"Authorization": f"Bearer {token}"}
            assert api.get("/api/v1/me", headers=headers).status_code == 200
            with migrator.begin() as connection:
                connection.execute(
                    text("UPDATE collectvault.users SET display_name = :name, is_moderator = :moderator WHERE id = :id"),
                    {"id": subject, "name": f"Phase 4 {role}", "moderator": role == "moderator"},
                )
            people[role] = Member(UUID(subject), headers)
    return people


@pytest.fixture(scope="module")
def variant(settings):
    with TestClient(create_app(settings)) as api:
        items = api.get("/api/v1/catalog/variants", params={"q": "025"}).json()["items"]
    assert items, "The disposable stack needs the demo catalogue."
    return items[0]["id"]


@pytest.fixture
def api(settings):
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture(autouse=True)
def quiet_queue(migrator):
    """Park jobs left by earlier tests so each worker pass sees only this test's attempts."""
    park(migrator)


@pytest.fixture
def stripe():
    return StripeStandIn()


@pytest.fixture
def worker(runtime, stripe):
    return CheckoutWorker(runtime, stripe, idle_seconds=0)


@pytest.fixture
def crashing(runtime, stripe):
    """A worker whose short lease lets a successor take over soon after it dies.

    Background renewal is off to model a dying or frozen process (Phase 5, N2): a live worker renews its lease.
    """
    return CheckoutWorker(runtime, stripe, lease_seconds=LEASE, idle_seconds=0, renew=False)


# Helpers -----------------------------------------------------------------------------------------------------


def run_sql(engine, statement: str, **values):
    with engine.begin() as connection:
        return connection.execute(text(statement), values)


def park(migrator, *keep: UUID):
    run_sql(
        migrator,
        "UPDATE collectvault.checkout_jobs SET run_after = NULL, lease_token = NULL, lease_until = NULL "
        "WHERE attempt_id NOT IN (SELECT id FROM collectvault.payment_attempts WHERE order_id = ANY(CAST(:keep AS uuid[])))",
        keep=list(keep),
    )


def listing(api, migrator, seller, variant, *, price=600, condition="NM") -> UUID:
    created = api.post("/api/v1/seller/listings", headers=seller.headers, json={
        "variant_id": variant, "condition": condition, "price_minor": price, "description": "Synthetic Phase 4 card",
    })
    assert created.status_code == 201
    id = UUID(created.json()["id"])
    # Activated directly. Photo publishing is covered by Phase 3 and by the held-photo check below.
    run_sql(migrator, "UPDATE collectvault.listings SET status = 'active', version = version + 1 WHERE id = :id", id=id)
    return id


def body_for(api, buyer, listing_id, **changes) -> dict:
    quote = api.get(f"/api/v1/listings/{listing_id}/quote", headers=buyer.headers)
    assert quote.status_code == 200
    data = quote.json()
    return {
        "listing_id": str(listing_id), "expected_listing_version": data["listing_version"],
        "expected_total_minor": data["totals"]["total_minor"], "shipping_address": dict(ADDRESS),
    } | changes


def post_checkout(client, buyer, body, key=None):
    return client.post(CHECKOUT, headers=buyer.headers | {"Idempotency-Key": str(key or uuid4())}, json=body)


def reserve(api, buyer, listing_id) -> UUID:
    response = post_checkout(api, buyer, body_for(api, buyer, listing_id))
    assert response.status_code == 202
    return UUID(response.json()["id"])


def state(migrator, order_id) -> dict:
    with migrator.connect() as connection:
        return dict(connection.execute(text("""
            SELECT o.status, o.closed_reason, o.cancel_request_reason, o.total_minor,
                   a.id AS attempt_id, a.state AS attempt, a.stripe_session_id AS session_id,
                   a.stripe_payment_intent_id AS intent_id, a.review_code,
                   a.creation_started_at IS NOT NULL AS marker, a.checkout_url IS NOT NULL AS url_stored,
                   r.status AS hold, l.id AS listing_id, l.status AS listing, l.version AS listing_version,
                   j.run_after, j.wake_version, j.failure_count, j.last_error_code,
                   j.lease_token IS NOT NULL AS leased, j.run_after IS NULL AS parked,
                   coalesce(j.run_after <= clock_timestamp(), false) AS due
            FROM collectvault.orders o
            JOIN collectvault.payment_attempts a ON a.order_id = o.id
            JOIN collectvault.reservations r ON r.order_id = o.id
            JOIN collectvault.listings l ON l.id = o.listing_id
            JOIN collectvault.checkout_jobs j ON j.attempt_id = a.id
            WHERE o.id = :id
        """), {"id": order_id}).mappings().one())


def outcome(row: dict) -> dict:
    return {key: row[key] for key in OUTCOME}


def actions(migrator, order_id) -> list[str]:
    with migrator.connect() as connection:
        return sorted(connection.scalars(text(
            "SELECT action FROM collectvault.audit_events WHERE target_type = 'order' AND target_id = :id"
        ), {"id": order_id}))


def drain(worker, rounds=12) -> int:
    """Run worker passes until nothing is due now."""
    total = 0
    for _ in range(rounds):
        leased = worker.run_once()
        if not leased:
            return total
        total += leased
    raise AssertionError("The checkout queue did not settle.")


def attempt_sql(migrator, statement: str, order_id):
    run_sql(migrator, statement, id=order_id)


def make_due(migrator, order_id):
    """The scheduled poll time arrived."""
    attempt_sql(migrator, (
        "UPDATE collectvault.checkout_jobs SET run_after = clock_timestamp() "
        "WHERE attempt_id = (SELECT id FROM collectvault.payment_attempts WHERE order_id = :id)"
    ), order_id)


def past_create_cutoff(migrator, order_id):
    attempt_sql(migrator, (
        "UPDATE collectvault.payment_attempts SET create_until = clock_timestamp() - interval '1 second' "
        "WHERE order_id = :id"
    ), order_id)


def past_provider_expiry(migrator, order_id):
    """The local deadline passed. The stand-in session stays open until it is told otherwise."""
    attempt_sql(migrator, (
        "UPDATE collectvault.reservations "
        "SET provider_expires_at = date_trunc('second', clock_timestamp()) - interval '3 minutes' WHERE order_id = :id"
    ), order_id)


def send(api, settings, event, *, timestamp=None, header=None):
    payload = event if isinstance(event, bytes) else json.dumps(event).encode()
    signature = header if header is not None else sign_payload(
        payload, settings.stripe_webhook_secret, timestamp or int(time.time()),
    )
    return api.post(WEBHOOK, content=payload, headers={"Stripe-Signature": signature, "Content-Type": "application/json"})


def stored_events(migrator, session_id) -> list:
    with migrator.connect() as connection:
        return connection.execute(text(
            "SELECT event_id, type, attempt_id FROM collectvault.stripe_events WHERE session_id = :id "
            "ORDER BY received_at, event_id"
        ), {"id": session_id}).all()


def count(migrator, statement: str, **values) -> int:
    with migrator.connect() as connection:
        return connection.scalar(text(statement), values)


@contextmanager
def holding_listing(migrator, listing_id):
    """An independent session holds the listing row lock until the block exits."""
    with migrator.begin() as connection:
        connection.execute(text("SELECT 1 FROM collectvault.listings WHERE id = :id FOR UPDATE"), {"id": listing_id})
        yield


def wait_for_waiters(migrator, expected, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if count(migrator, "SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted") >= expected:
            return
        time.sleep(0.02)
    raise AssertionError(f"Expected {expected} sessions to queue on the held listing lock.")


def race(migrator, listing_id, first_call, second_call):
    """Queue two requests behind a held listing lock in a known order, then release it."""
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        with holding_listing(migrator, listing_id):
            first = pool.submit(first_call)
            wait_for_waiters(migrator, 1)
            second = pool.submit(second_call)
            wait_for_waiters(migrator, 2)
        return first.result(timeout=15), second.result(timeout=15)
    finally:
        pool.shutdown()


def hide(api, moderator, listing_id):
    return api.post(f"/api/v1/admin/listings/{listing_id}/hide", headers=moderator.headers,
                    json={"reason": "Synthetic moderation"})


def run_module(module: str, *args: str, env: dict | None = None):
    return subprocess.run(
        [sys.executable, "-m", module, *args], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60,
    )


# Happy path, reads and validation -------------------------------------------------------------------------------


def test_reserve_pay_confirm_once_and_ignore_redelivery(api, settings, migrator, members, variant, stripe, worker):
    seller, buyer, rival = members["seller"], members["buyer"], members["rival"]
    listing_id = listing(api, migrator, seller, variant, price=1250)
    quote = api.get(f"/api/v1/listings/{listing_id}/quote", headers=buyer.headers)
    assert quote.status_code == 200 and quote.headers["cache-control"] == "no-store"
    assert quote.json()["totals"] == {
        "currency": "MYR", "subtotal_minor": 1250, "shipping_minor": 800, "tax_minor": 0, "total_minor": 2050,
    }
    version = quote.json()["listing_version"]

    key, body = uuid4(), body_for(api, buyer, listing_id)
    created = post_checkout(api, buyer, body, key)
    assert created.status_code == 202 and created.headers["cache-control"] == "no-store"
    order = created.json()
    order_id = UUID(order["id"])
    assert created.headers["location"] == f"/api/v1/orders/{order_id}"
    assert order["status"] == "pending_payment" and order["closed_reason"] is None
    assert order["fulfilment_status"] is None and "shipping_address" not in order
    replay = post_checkout(api, buyer, body, key)
    assert replay.status_code == 200 and replay.json() == order
    assert replay.headers["location"] == created.headers["location"]

    detail = api.get(f"/api/v1/listings/{listing_id}").json()
    assert detail["availability"] == "reserved" and detail["version"] == version + 1
    expect_error(api.get(f"/api/v1/listings/{listing_id}/quote", headers=rival.headers), 409, "LISTING_UNAVAILABLE")
    view = api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()
    assert view == {"order_id": str(order_id), "order_status": "pending_payment", "state": "preparing",
                    "checkout_url": None, "expires_at": None}

    assert drain(worker) == 1
    opened = state(migrator, order_id)
    session_id = opened["session_id"]
    assert opened["attempt"] == "open" and opened["hold"] == "held" and opened["url_stored"]
    assert stripe.count("create") == 1
    create_key, api_version, form = stripe.create_bodies[0]
    assert create_key == f"collectvault-checkout-{opened['attempt_id']}" and api_version == STRIPE_API_VERSION
    session = stripe.sessions[session_id]
    assert session["amount_total"] == 2050 and session["currency"] == "myr" and session["mode"] == "payment"
    assert session["metadata"] == {"order_id": str(order_id), "attempt_id": str(opened["attempt_id"])}
    view = api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()
    assert view["state"] == "ready" and view["checkout_url"] == session["url"] and view["expires_at"]

    # Paying and returning to the order page changes nothing until verified provider evidence is reconciled.
    stripe.pay(session_id)
    for _ in range(3):
        assert api.get(f"/api/v1/orders/{order_id}", headers=buyer.headers).json()["status"] == "pending_payment"
        assert api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).status_code == 200
    assert outcome(state(migrator, order_id)) == outcome(opened)

    event = stripe.event(session_id, "checkout.session.completed")
    assert send(api, settings, event).status_code == 204
    assert [row.event_id for row in stored_events(migrator, session_id)] == [event["id"]]
    woken = state(migrator, order_id)
    assert woken["due"] and woken["wake_version"] == opened["wake_version"] + 1
    assert drain(worker) == 1
    confirmed = state(migrator, order_id)
    assert confirmed["status"] == "confirmed" and confirmed["attempt"] == "captured" and confirmed["hold"] == "consumed"
    assert confirmed["listing"] == "sold" and confirmed["listing_version"] == opened["listing_version"] + 1
    assert confirmed["intent_id"].startswith("pi_") and not confirmed["url_stored"] and confirmed["parked"]
    assert actions(migrator, order_id).count("payment_captured") == 1

    # A duplicate is not stored again. A redelivery under a new ID is re-verified and changes nothing.
    assert send(api, settings, event).status_code == 204
    assert state(migrator, order_id)["wake_version"] == confirmed["wake_version"]
    assert send(api, settings, stripe.event(session_id, "checkout.session.completed")).status_code == 204
    assert drain(worker) == 1
    assert outcome(state(migrator, order_id)) == outcome(confirmed)
    assert actions(migrator, order_id).count("payment_captured") == 1

    detail = api.get(f"/api/v1/orders/{order_id}", headers=buyer.headers).json()
    assert detail["status"] == "confirmed" and detail["fulfilment_status"] == "unshipped" and detail["confirmed_at"]
    assert detail["shipping_address"] == ADDRESS and detail["cancel_requested"] is False
    assert api.get(f"/api/v1/orders/{order_id}", headers=seller.headers).status_code == 200
    expect_error(api.get(f"/api/v1/orders/{order_id}", headers=rival.headers), 404, "NOT_FOUND")
    expect_error(api.get(f"/api/v1/orders/{order_id}/checkout", headers=seller.headers), 404, "NOT_FOUND")
    view = api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()
    assert view["state"] == "closed" and view["checkout_url"] is None and view["expires_at"] is None
    expect_error(api.get(f"/api/v1/listings/{listing_id}"), 404, "NOT_FOUND")
    expect_error(api.get(f"/api/v1/listings/{listing_id}/quote", headers=rival.headers), 409, "LISTING_UNAVAILABLE")
    expect_error(api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers), 409, "INVALID_STATE")


def test_quote_reserve_validation_and_order_access(api, migrator, members, variant):
    seller, buyer, rival = members["seller"], members["buyer"], members["rival"]
    listing_id = listing(api, migrator, seller, variant, condition="DMG")
    quote_path = f"/api/v1/listings/{listing_id}/quote"
    expect_error(api.get(quote_path), 401, "UNAUTHENTICATED")
    expect_error(api.get(quote_path, headers=seller.headers), 403, "SELF_PURCHASE")
    expect_error(api.get(f"/api/v1/listings/{uuid4()}/quote", headers=buyer.headers), 404, "NOT_FOUND")
    draft = api.post("/api/v1/seller/listings", headers=seller.headers, json={
        "variant_id": variant, "condition": "NM", "price_minor": 500,
    }).json()["id"]
    expect_error(api.get(f"/api/v1/listings/{draft}/quote", headers=buyer.headers), 404, "NOT_FOUND")

    body = body_for(api, buyer, listing_id)
    expect_error(post_checkout(api, seller, body), 403, "SELF_PURCHASE")
    for invalid in (
        body | {"shipping_address": ADDRESS | {"postal_code": "4000"}},
        body | {"shipping_address": ADDRESS | {"country": "SG"}},
        body | {"shipping_address": ADDRESS | {"phone": "0123"}},
        body | {"shipping_address": ADDRESS | {"line1": "Line\nbreak"}},
        body | {"expected_total_minor": str(body["expected_total_minor"])},
        body | {"coupon": "SYNTHETIC"},
    ):
        response = post_checkout(api, buyer, invalid)
        assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_FAILED"
    assert api.post(CHECKOUT, headers=buyer.headers, json=body).status_code == 422
    assert post_checkout(api, buyer, body, uuid1()).status_code == 422
    expect_error(post_checkout(api, buyer, body | {"expected_total_minor": body["expected_total_minor"] + 1}),
                 409, "QUOTE_CHANGED")
    expect_error(post_checkout(api, buyer, body | {"expected_listing_version": body["expected_listing_version"] + 1}),
                 409, "QUOTE_CHANGED")
    assert count(migrator, "SELECT count(*) FROM collectvault.orders WHERE listing_id = :id", id=listing_id) == 0

    page = {"variant_id": variant, "condition": "DMG", "sort": "newest", "limit": 50}
    assert str(listing_id) in {row["id"] for row in api.get("/api/v1/listings", params=page).json()["items"]}
    order_id = reserve(api, buyer, listing_id)
    assert str(listing_id) not in {row["id"] for row in api.get("/api/v1/listings", params=page).json()["items"]}
    assert api.get(f"/api/v1/listings/{listing_id}").json()["availability"] == "reserved"
    assert api.get(f"/api/v1/seller/listings/{listing_id}", headers=seller.headers).json()["availability"] == "reserved"

    for member in (seller, rival):
        expect_error(api.get(f"/api/v1/orders/{order_id}", headers=member.headers), 404, "NOT_FOUND")
        expect_error(api.get(f"/api/v1/orders/{order_id}/checkout", headers=member.headers), 404, "NOT_FOUND")
        expect_error(api.post(f"/api/v1/orders/{order_id}/cancel", headers=member.headers), 404, "NOT_FOUND")
    expect_error(api.get(f"/api/v1/orders/{uuid4()}", headers=buyer.headers), 404, "NOT_FOUND")
    assert api.get("/api/v1/orders/not-a-uuid", headers=buyer.headers).status_code == 422
    expect_error(api.get(f"/api/v1/orders/{order_id}"), 401, "UNAUTHENTICATED")


# Row 1 and 2: competing reservations and idempotency --------------------------------------------------------------


def test_two_buyers_race_for_one_listing(settings, migrator, members, variant):
    with TestClient(create_app(settings)) as first, TestClient(create_app(settings)) as second:
        listing_id = listing(first, migrator, members["seller"], variant)
        bodies = {name: body_for(first, members[name], listing_id) for name in ("buyer", "rival")}
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            with holding_listing(migrator, listing_id):
                futures = [
                    pool.submit(post_checkout, client, members[name], bodies[name])
                    for client, name in ((first, "buyer"), (second, "rival"))
                ]
                wait_for_waiters(migrator, 2)
            responses = [future.result(timeout=15) for future in futures]
        finally:
            pool.shutdown()
    assert sorted(response.status_code for response in responses) == [202, 409]
    expect_error(next(r for r in responses if r.status_code == 409), 409, "LISTING_UNAVAILABLE")
    with migrator.connect() as connection:
        counts = connection.execute(text("""
            SELECT (SELECT count(*) FROM collectvault.orders WHERE listing_id = :id),
                   (SELECT count(*) FROM collectvault.reservations WHERE listing_id = :id AND status = 'held'),
                   (SELECT count(*) FROM collectvault.payment_attempts a
                      JOIN collectvault.orders o ON o.id = a.order_id WHERE o.listing_id = :id),
                   (SELECT count(*) FROM collectvault.checkout_jobs j JOIN collectvault.payment_attempts a
                      ON a.id = j.attempt_id JOIN collectvault.orders o ON o.id = a.order_id WHERE o.listing_id = :id),
                   (SELECT count(*) FROM collectvault.idempotency_keys k
                      WHERE k.buyer_id IN (:buyer, :rival) AND k.order_id IN
                      (SELECT id FROM collectvault.orders WHERE listing_id = :id))
        """), {"id": listing_id, "buyer": members["buyer"].id, "rival": members["rival"].id}).one()
    assert tuple(counts) == (1, 1, 1, 1, 1)


def test_same_key_replays_changed_body_conflicts_and_rollback_leaves_nothing(settings, migrator, members, variant):
    buyer = members["buyer"]
    with TestClient(create_app(settings)) as first, TestClient(create_app(settings)) as second:
        listing_id = listing(first, migrator, members["seller"], variant)
        body, key = body_for(first, buyer, listing_id), uuid4()
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            with holding_listing(migrator, listing_id):
                futures = [pool.submit(post_checkout, client, buyer, body, key) for client in (first, second)]
                wait_for_waiters(migrator, 2)
            responses = [future.result(timeout=15) for future in futures]
        finally:
            pool.shutdown()
        assert sorted(response.status_code for response in responses) == [200, 202]
        assert responses[0].json()["id"] == responses[1].json()["id"]
        assert count(migrator, "SELECT count(*) FROM collectvault.orders WHERE listing_id = :id", id=listing_id) == 1

        changed = body | {"shipping_address": ADDRESS | {"line1": "2 Test Lane"}}
        expect_error(post_checkout(first, buyer, changed, key), 409, "IDEMPOTENCY_KEY_REUSED")
        padded = body | {"shipping_address": ADDRESS | {"city": "  Test City  "}}
        assert post_checkout(second, buyer, padded, key).status_code == 200
        # Keys are scoped per buyer: the same key from another buyer is a new request for a held listing.
        expect_error(post_checkout(first, members["rival"], body, key), 409, "LISTING_UNAVAILABLE")

        other = listing(first, migrator, members["seller"], variant)
        fresh, retry_key = body_for(first, buyer, other), uuid4()
        expect_error(post_checkout(first, buyer, fresh | {"expected_total_minor": 1}, retry_key), 409, "QUOTE_CHANGED")
        assert count(
            migrator, "SELECT count(*) FROM collectvault.idempotency_keys WHERE buyer_id = :buyer AND key = :key",
            buyer=buyer.id, key=retry_key,
        ) == 0
        assert count(migrator, "SELECT count(*) FROM collectvault.orders WHERE listing_id = :id", id=other) == 0
        assert first.get(f"/api/v1/listings/{other}").json()["availability"] == "available"
        assert post_checkout(first, buyer, fresh, retry_key).status_code == 202


# Row 3: listing changes racing with checkout -----------------------------------------------------------------------


def test_seller_and_moderator_changes_race_with_checkout(api, migrator, members, variant, stripe, worker):
    seller, buyer, moderator = members["seller"], members["buyer"], members["moderator"]

    def seller_path(id):
        return f"/api/v1/seller/listings/{id}"

    # Checkout first: the edit fails its version check and the order keeps the quoted price.
    first = listing(api, migrator, seller, variant, price=700)
    body = body_for(api, buyer, first)
    version = body["expected_listing_version"]
    reserved, edited = race(
        migrator, first, lambda: post_checkout(api, buyer, body),
        lambda: api.patch(seller_path(first), headers=seller.headers, json={"expected_version": version, "price_minor": 900}),
    )
    assert reserved.status_code == 202 and reserved.json()["totals"]["subtotal_minor"] == 700
    expect_error(edited, 409, "VERSION_CONFLICT")
    managed = api.get(seller_path(first), headers=seller.headers).json()
    assert managed["price_minor"] == 700 and managed["availability"] == "reserved"
    current = {"expected_version": managed["version"]}
    expect_error(api.patch(seller_path(first), headers=seller.headers, json=current | {"price_minor": 900}),
                 409, "INVALID_STATE")
    expect_error(api.post(f"{seller_path(first)}/pause", headers=seller.headers, json=current), 409, "INVALID_STATE")
    expect_error(api.post(f"{seller_path(first)}/publish", headers=seller.headers, json=current), 409, "INVALID_STATE")
    photo = api.put(f"{seller_path(first)}/images/{uuid4()}", headers=seller.headers,
                    files={"file": ("card.bin", image_bytes(), "application/octet-stream")})
    expect_error(photo, 409, "INVALID_STATE")
    expect_error(api.delete(f"{seller_path(first)}/images/{uuid4()}", headers=seller.headers), 409, "INVALID_STATE")
    assert api.get(seller_path(first), headers=seller.headers).json()["version"] == managed["version"]

    # Edit first: checkout sees a changed quote. A fresh quote then reserves at the new price.
    second = listing(api, migrator, seller, variant, price=700)
    body = body_for(api, buyer, second)
    version = body["expected_listing_version"]
    edited, reserved = race(
        migrator, second,
        lambda: api.patch(seller_path(second), headers=seller.headers, json={"expected_version": version, "price_minor": 900}),
        lambda: post_checkout(api, buyer, body),
    )
    assert edited.status_code == 200 and edited.json()["price_minor"] == 900
    expect_error(reserved, 409, "QUOTE_CHANGED")
    retry = post_checkout(api, buyer, body_for(api, buyer, second))
    assert retry.status_code == 202 and retry.json()["totals"]["subtotal_minor"] == 900

    # Pause first: checkout no longer finds the listing.
    third = listing(api, migrator, seller, variant)
    body = body_for(api, buyer, third)
    paused, reserved = race(
        migrator, third,
        lambda: api.post(f"{seller_path(third)}/pause", headers=seller.headers,
                         json={"expected_version": body["expected_listing_version"]}),
        lambda: post_checkout(api, buyer, body),
    )
    assert paused.status_code == 200
    expect_error(reserved, 404, "NOT_FOUND")

    # Checkout first, then a moderator hide: the hold stays and cancellation is queued.
    fourth = listing(api, migrator, seller, variant)
    body = body_for(api, buyer, fourth)
    reserved, hidden = race(migrator, fourth, lambda: post_checkout(api, buyer, body), lambda: hide(api, moderator, fourth))
    assert reserved.status_code == 202 and hidden.status_code == 200
    assert hidden.json()["status"] == "moderated" and hidden.json()["availability"] == "reserved"
    order_id = UUID(reserved.json()["id"])
    held = state(migrator, order_id)
    assert held["hold"] == "held" and held["cancel_request_reason"] == "moderated" and held["due"]
    assert "checkout_cancel_requested" in actions(migrator, order_id)
    expect_error(api.get(f"/api/v1/listings/{fourth}"), 404, "NOT_FOUND")
    # Creation never started, so the worker releases without calling Stripe and the listing stays hidden.
    park(migrator, order_id)
    assert drain(worker) == 1
    released = state(migrator, order_id)
    assert released["status"] == "cancelled" and released["closed_reason"] == "moderated"
    assert released["hold"] == "released" and released["listing"] == "moderated" and stripe.calls == []
    expect_error(api.get(f"/api/v1/listings/{fourth}"), 404, "NOT_FOUND")

    # Hide first: checkout no longer finds the listing.
    fifth = listing(api, migrator, seller, variant)
    body = body_for(api, buyer, fifth)
    hidden, reserved = race(migrator, fifth, lambda: hide(api, moderator, fifth), lambda: post_checkout(api, buyer, body))
    assert hidden.status_code == 200
    expect_error(reserved, 404, "NOT_FOUND")


# Row 4: crash recovery -----------------------------------------------------------------------------------------------


def test_crash_after_reserve_and_after_job_lease(api, migrator, runtime, members, variant, stripe, worker):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    reserved = state(migrator, order_id)
    assert reserved["attempt"] == "unstarted" and reserved["due"]  # committed with its job: nothing else to restart

    leases = jobs.lease_due(runtime, limit=10, lease_seconds=LEASE)  # this worker dies holding the lease
    assert [lease.attempt_id for lease in leases] == [reserved["attempt_id"]]
    assert worker.run_once() == 0
    time.sleep(LEASE + 0.2)
    assert drain(worker) == 1
    taken = state(migrator, order_id)
    assert taken["attempt"] == "open" and stripe.count("create") == 1
    assert not jobs.complete(runtime, leases[0], delay=0)  # the dead worker's late completion is fenced off
    assert state(migrator, order_id)["run_after"] == taken["run_after"]


def test_crash_after_creation_marker_resends_the_same_request(api, migrator, members, variant, stripe, worker, crashing):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    stripe.inject("create", "crash_before")
    with pytest.raises(SimulatedCrash):
        crashing.run_once()
    marked = state(migrator, order_id)
    assert marked["attempt"] == "creating" and marked["marker"] and marked["session_id"] is None
    assert stripe.sessions == {} and marked["leased"]
    assert worker.run_once() == 0
    time.sleep(LEASE + 0.2)
    assert drain(worker) == 1
    assert state(migrator, order_id)["attempt"] == "open"
    assert len(stripe.sessions) == 1 and len(stripe.create_bodies) == 2 and len(set(stripe.create_bodies)) == 1


def test_crash_after_stripe_accepts_before_local_bind(api, migrator, members, variant, stripe, worker, crashing):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    stripe.inject("create", "crash_after")
    with pytest.raises(SimulatedCrash):
        crashing.run_once()
    assert len(stripe.sessions) == 1 and state(migrator, order_id)["session_id"] is None
    time.sleep(LEASE + 0.2)
    assert drain(worker) == 1
    bound = state(migrator, order_id)
    assert bound["attempt"] == "open" and bound["session_id"] == next(iter(stripe.sessions))
    assert len(stripe.sessions) == 1 and len(stripe.create_bodies) == 2 and len(set(stripe.create_bodies)) == 1


def test_timeouts_retry_the_same_create_inside_the_window(api, migrator, members, variant, stripe, worker):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    stripe.inject("create", "timeout_before", "timeout_after")
    assert drain(worker) == 1
    first = state(migrator, order_id)
    assert first["attempt"] == "creating" and first["failure_count"] == 1
    assert first["last_error_code"] == "provider_timeout" and not first["due"] and stripe.sessions == {}
    make_due(migrator, order_id)
    assert drain(worker) == 1
    second = state(migrator, order_id)
    assert second["failure_count"] == 2 and second["session_id"] is None and len(stripe.sessions) == 1
    make_due(migrator, order_id)
    assert drain(worker) == 1
    bound = state(migrator, order_id)
    assert bound["attempt"] == "open" and bound["failure_count"] == 0 and bound["last_error_code"] is None
    assert len(stripe.sessions) == 1 and len(stripe.create_bodies) == 3 and len(set(stripe.create_bodies)) == 1


def test_never_started_attempt_closes_at_the_create_cutoff(api, migrator, members, variant, stripe, worker):
    listing_id = listing(api, migrator, members["seller"], variant)
    order_id = reserve(api, members["buyer"], listing_id)
    past_create_cutoff(migrator, order_id)
    assert drain(worker) == 1
    closed = state(migrator, order_id)
    assert closed["status"] == "cancelled" and closed["closed_reason"] == "setup_timeout"
    assert closed["attempt"] == "closed_unpaid" and closed["hold"] == "released" and closed["listing"] == "active"
    assert stripe.calls == []
    assert api.get(f"/api/v1/listings/{listing_id}").json()["availability"] == "available"
    reserve(api, members["rival"], listing_id)


def test_cancel_before_creation_releases_without_provider_calls(api, migrator, members, variant, stripe, worker):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    requested = api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers)
    assert requested.status_code == 202
    assert requested.json()["cancel_requested"] is True and requested.json()["status"] == "pending_payment"
    assert api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()["state"] == "closing"
    assert drain(worker) == 1
    closed = state(migrator, order_id)
    assert closed["closed_reason"] == "buyer_cancelled" and closed["hold"] == "released" and stripe.calls == []
    again = api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers)
    assert again.status_code == 200 and again.json()["status"] == "cancelled"


def test_lost_create_past_cutoff_waits_in_review_for_operator_evidence(
    api, migrator, runtime, members, variant, stripe, worker,
):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    stripe.inject("create", "timeout_after")
    assert drain(worker) == 1
    past_create_cutoff(migrator, order_id)
    make_due(migrator, order_id)
    assert drain(worker) == 1
    review = state(migrator, order_id)
    assert review["status"] == "pending_payment" and review["attempt"] == "creating"
    assert review["review_code"] == "creation_unknown" and review["hold"] == "held" and review["parked"]
    assert stripe.count("create") == 1  # no create after the cutoff
    view = api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()
    assert view["state"] == "review" and view["checkout_url"] is None
    expect_error(api.get(f"/api/v1/listings/{review['listing_id']}/quote", headers=members["rival"].headers),
                 409, "LISTING_UNAVAILABLE")
    session_id = next(iter(stripe.sessions))

    dry = operator_reconcile(runtime, stripe, order_id, session_id, apply=False, operator="synthetic-operator")
    assert dry["result"] == "dry_run" and dry["evidence"] == "open" and "https://" not in json.dumps(dry)
    assert state(migrator, order_id) == review

    other_order = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    foreign = state(migrator, other_order)["session_id"]
    refused = operator_reconcile(runtime, stripe, order_id, foreign, apply=True, operator="synthetic-operator")
    assert refused["result"] == "session_not_for_order" and outcome(state(migrator, order_id)) == outcome(review)

    applied = operator_reconcile(runtime, stripe, order_id, session_id, apply=True, operator="synthetic-operator")
    assert applied["result"] == "bound"
    bound = state(migrator, order_id)
    assert bound["session_id"] == session_id and bound["attempt"] == "open" and bound["review_code"] is None
    assert bound["due"] and "operator_reconciliation" in actions(migrator, order_id)
    assert api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()["state"] == "ready"
    stripe.pay(session_id)
    park(migrator, order_id)
    assert drain(worker) == 1
    assert state(migrator, order_id)["status"] == "confirmed"


def test_matching_event_recovers_an_unbound_session(api, settings, migrator, members, variant, stripe, worker, crashing):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    stripe.inject("create", "crash_after")
    with pytest.raises(SimulatedCrash):
        crashing.run_once()
    past_create_cutoff(migrator, order_id)
    time.sleep(LEASE + 0.2)
    assert drain(worker) == 1
    assert state(migrator, order_id)["review_code"] == "creation_unknown"
    session_id = next(iter(stripe.sessions))
    stripe.expire_now(session_id)
    assert send(api, settings, stripe.event(session_id, "checkout.session.expired")).status_code == 204
    (stored,) = stored_events(migrator, session_id)
    assert stored.attempt_id == state(migrator, order_id)["attempt_id"]
    assert drain(worker) == 1
    released = state(migrator, order_id)
    assert released["session_id"] == session_id and released["review_code"] is None
    assert released["status"] == "cancelled" and released["closed_reason"] == "expired" and released["hold"] == "released"
    assert stripe.count("create") == 1


# Row 5: overlapping workers ------------------------------------------------------------------------------------------


def test_two_workers_lease_one_job_once(api, migrator, runtime, members, variant):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    barrier = Barrier(2)

    def lease(_):
        barrier.wait(5)
        return jobs.lease_due(runtime, limit=5, lease_seconds=30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lease, range(2)))
    assert sorted(len(result) for result in results) == [0, 1]
    assert state(migrator, order_id)["leased"]


def test_stale_worker_cannot_overwrite_its_successor(api, migrator, runtime, members, variant, stripe, crashing):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    successor = CheckoutWorker(runtime, stripe, idle_seconds=0)
    wait, entered, release = gate()
    stripe.inject("create", wait)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        stale = pool.submit(crashing.run_once)
        assert entered.wait(5)
        assert successor.run_once() == 0  # the first lease is still live
        time.sleep(LEASE + 0.2)  # the first worker stalls inside the provider call past its lease
        assert successor.run_once() == 1
        taken = state(migrator, order_id)
        assert taken["attempt"] == "open" and not taken["leased"]
    finally:
        release.set()
        result = stale.result(timeout=15)
        pool.shutdown()
    assert result == 1
    after = state(migrator, order_id)
    for key in ("run_after", "wake_version", "failure_count", "leased", "session_id", "attempt"):
        assert after[key] == taken[key]
    assert len(stripe.sessions) == 1 and len(stripe.create_bodies) == 2 and len(set(stripe.create_bodies)) == 1


def test_wake_during_processing_is_preserved(api, settings, migrator, members, variant, stripe, worker):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]

    def pay_and_notify():
        stripe.pay(session_id)
        assert send(api, settings, stripe.event(session_id, "checkout.session.completed")).status_code == 204

    # The worker reads an open session, then the payment and its webhook land before it finishes.
    stripe.inject("retrieve", ("after", pay_and_notify))
    make_due(migrator, order_id)
    before = state(migrator, order_id)
    assert worker.run_once() == 1
    stale = state(migrator, order_id)
    assert stale["status"] == "pending_payment" and stale["wake_version"] == before["wake_version"] + 1
    assert stale["due"] and not stale["leased"]
    assert drain(worker) == 1
    assert state(migrator, order_id)["status"] == "confirmed"


def test_concurrent_verified_capture_transitions_once(api, migrator, runtime, members, variant, stripe, worker):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    row = state(migrator, order_id)
    stripe.pay(row["session_id"])
    session = stripe.retrieve_session(row["session_id"])
    intent = stripe.retrieve_payment_intent(session.payment_intent)
    barrier = Barrier(2)

    def apply(source):
        barrier.wait(5)
        return transact(runtime, lambda connection: apply_observation(
            connection, lock_aggregate(connection, row["attempt_id"]), session, intent, source=source,
        ))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(apply, ("worker", "operator")))
    assert results == ["confirmed", "noop"]
    assert actions(migrator, order_id).count("payment_captured") == 1
    assert state(migrator, order_id)["listing_version"] == row["listing_version"] + 1


# Row 6: webhook input ------------------------------------------------------------------------------------------------


def test_webhook_verification_duplicates_and_out_of_order_events(
    api, settings, migrator, members, variant, stripe, worker,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    session_id = opened["session_id"]
    stripe.pay(session_id)
    event = stripe.event(session_id, "checkout.session.completed")
    payload = json.dumps(event).encode()
    now = int(time.time())
    signed = sign_payload(payload, settings.stripe_webhook_secret, now)
    session_object = event["data"]["object"]
    for response in (
        api.post(WEBHOOK, content=payload, headers={"Stripe-Signature": sign_payload(payload, "whsec_wrong", now)}),
        api.post(WEBHOOK, content=payload),
        api.post(WEBHOOK, content=payload + b" ", headers={"Stripe-Signature": signed}),
        send(api, settings, event, timestamp=now - 301),
        send(api, settings, event, header=f"t={now}"),
        send(api, settings, b"not json"),
        send(api, settings, event | {"livemode": True}),
        send(api, settings, event | {"id": "evt_bad-id"}),
        send(api, settings, event | {"data": {"object": session_object | {"livemode": True}}}),
        send(api, settings, event | {"data": {"object": session_object | {"id": "cs_live_synthetic"}}}),
        api.post(WEBHOOK, content=b" " * (MAX_WEBHOOK_BYTES + 1), headers={"Stripe-Signature": signed}),
    ):
        expect_error(response, 400, "INVALID_WEBHOOK")
    assert stored_events(migrator, session_id) == []
    assert state(migrator, order_id)["wake_version"] == opened["wake_version"]

    irrelevant = {"id": f"evt_{uuid4().hex}", "object": "event", "type": "payment_intent.succeeded",
                  "livemode": False, "data": {"object": {"id": "pi_synthetic", "object": "payment_intent"}}}
    assert send(api, settings, irrelevant).status_code == 204
    foreign_session = f"cs_test_{uuid4().hex}"
    foreign = event | {"id": f"evt_{uuid4().hex}",
                       "data": {"object": session_object | {"id": foreign_session, "metadata": {}}}}
    assert send(api, settings, foreign).status_code == 204
    assert stored_events(migrator, foreign_session) == []
    unknown_session = f"cs_test_{uuid4().hex}"
    unknown = event | {"id": f"evt_{uuid4().hex}", "data": {"object": session_object | {
        "id": unknown_session, "metadata": {"order_id": str(uuid4()), "attempt_id": str(uuid4())},
    }}}
    assert send(api, settings, unknown).status_code == 204
    assert [row.attempt_id for row in stored_events(migrator, unknown_session)] == [None]  # unresolved, kept

    assert send(api, settings, event).status_code == 204
    assert send(api, settings, event).status_code == 204
    second = stripe.event(session_id, "checkout.session.completed")
    assert send(api, settings, second).status_code == 204
    rows = stored_events(migrator, session_id)
    assert sorted(row.event_id for row in rows) == sorted([event["id"], second["id"]])
    assert {row.attempt_id for row in rows} == {opened["attempt_id"]}
    assert state(migrator, order_id)["wake_version"] == opened["wake_version"] + 2
    assert drain(worker) == 1
    confirmed = state(migrator, order_id)
    assert confirmed["status"] == "confirmed" and actions(migrator, order_id).count("payment_captured") == 1

    # An expired notification after capture is re-verified with Stripe and changes nothing.
    late = stripe.event(session_id, "checkout.session.expired")
    late["data"]["object"] |= {"status": "expired", "payment_status": "unpaid"}
    assert send(api, settings, late).status_code == 204
    assert drain(worker) == 1
    assert outcome(state(migrator, order_id)) == outcome(confirmed)
    assert actions(migrator, order_id).count("payment_captured") == 1


def test_conflicting_sessions_are_flagged_and_kept_for_the_operator(
    api, settings, migrator, members, variant, stripe, worker,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    request = stripe.create_bodies[0]
    duplicate = stripe.create_session(
        FrozenCreate(request[1], tuple(parse_qsl(request[2].decode(), keep_blank_values=True))), "synthetic-other-key",
    )
    assert send(api, settings, stripe.event(duplicate.id, "checkout.session.expired")).status_code == 204
    assert drain(worker) == 1
    flagged = state(migrator, order_id)
    assert flagged["review_code"] == "conflicting_session" and flagged["session_id"] == opened["session_id"]
    assert flagged["status"] == "pending_payment" and flagged["hold"] == "held"
    assert api.get(f"/api/v1/orders/{order_id}/checkout", headers=members["buyer"].headers).json()["state"] == "review"
    # Verified payment on the bound session still confirms, and the incident stays visible.
    stripe.pay(opened["session_id"])
    make_due(migrator, order_id)
    assert drain(worker) == 1
    confirmed = state(migrator, order_id)
    assert confirmed["status"] == "confirmed" and confirmed["review_code"] == "conflicting_session"


def test_webhook_is_acknowledged_only_after_a_durable_write(api, settings, migrator, members, variant, stripe, worker):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]
    event = stripe.event(session_id, "checkout.session.completed")
    with TestClient(create_app(replace(settings, database_url=UNUSED_DB_URL))) as offline:
        expect_error(send(offline, settings, event), 503, "SERVICE_UNAVAILABLE")
    assert stored_events(migrator, session_id) == []
    assert send(api, settings, event).status_code == 204  # Stripe's retry
    assert len(stored_events(migrator, session_id)) == 1


# Row 7: payment against cancellation, expiry and moderation -----------------------------------------------------------


def test_payment_wins_over_buyer_cancellation(api, migrator, members, variant, stripe, worker):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]
    requested = api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers)
    assert requested.status_code == 202 and requested.json()["cancel_requested"] is True
    view = api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()
    assert view["state"] == "closing" and view["checkout_url"] is None
    stripe.pay(session_id)
    assert drain(worker) == 1
    confirmed = state(migrator, order_id)
    assert confirmed["status"] == "confirmed" and confirmed["closed_reason"] is None and confirmed["listing"] == "sold"
    assert confirmed["cancel_request_reason"] == "buyer_cancelled" and stripe.count("expire") == 0
    assert api.get(f"/api/v1/orders/{order_id}", headers=buyer.headers).json()["cancel_requested"] is True
    expect_error(api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers), 409, "INVALID_STATE")


def test_cancellation_releases_only_after_verified_expiry(api, migrator, members, variant, stripe, worker):
    buyer, rival = members["buyer"], members["rival"]
    listing_id = listing(api, migrator, members["seller"], variant)
    order_id = reserve(api, buyer, listing_id)
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]
    stripe.decline(session_id)
    assert api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers).status_code == 202

    stripe.inject("expire", "timeout_before")
    assert drain(worker) == 1
    waiting = state(migrator, order_id)
    assert waiting["status"] == "pending_payment" and waiting["hold"] == "held" and waiting["attempt"] == "open"
    assert stripe.count("expire") == 1 and not waiting["due"]
    expect_error(api.get(f"/api/v1/listings/{listing_id}/quote", headers=rival.headers), 409, "LISTING_UNAVAILABLE")

    # Stripe applies the next expire call but the reply is lost. A fresh retrieval proves non-payment.
    stripe.inject("expire", "timeout_after")
    make_due(migrator, order_id)
    assert drain(worker) == 1
    released = state(migrator, order_id)
    assert released["status"] == "cancelled" and released["closed_reason"] == "buyer_cancelled"
    assert released["attempt"] == "closed_unpaid" and released["hold"] == "released" and released["listing"] == "active"
    assert released["listing_version"] == waiting["listing_version"] + 1 and not released["url_stored"]
    assert actions(migrator, order_id).count("payment_closed_unpaid") == 1
    again = api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers)
    assert again.status_code == 200 and again.json()["closed_reason"] == "buyer_cancelled"
    reserve(api, rival, listing_id)


def test_local_deadline_alone_never_releases(api, settings, migrator, members, variant, stripe, worker):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]
    past_provider_expiry(migrator, order_id)
    assert api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()["state"] == "closing"
    make_due(migrator, order_id)
    assert drain(worker) == 1
    review = state(migrator, order_id)
    assert review["review_code"] == "open_past_expiry" and review["hold"] == "held"
    assert review["status"] == "pending_payment" and not review["due"]
    assert api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()["state"] == "review"

    stripe.expire_now(session_id)
    assert send(api, settings, stripe.event(session_id, "checkout.session.expired")).status_code == 204
    assert drain(worker) == 1
    released = state(migrator, order_id)
    assert released["closed_reason"] == "expired" and released["hold"] == "released" and released["review_code"] is None


def test_decline_then_retry_on_the_same_session_with_polling_only(api, migrator, members, variant, stripe, worker):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    session_id = opened["session_id"]
    stripe.decline(session_id)
    make_due(migrator, order_id)
    assert drain(worker) == 1
    assert outcome(state(migrator, order_id)) == outcome(opened)
    view = api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()
    assert view["state"] == "ready" and view["checkout_url"] == stripe.sessions[session_id]["url"]
    declined_intent = stripe.sessions[session_id]["payment_intent"]

    stripe.pay(session_id)  # the second card succeeds; no webhook is delivered
    make_due(migrator, order_id)
    assert drain(worker) == 1
    confirmed = state(migrator, order_id)
    assert confirmed["status"] == "confirmed" and confirmed["session_id"] == session_id
    assert confirmed["intent_id"] == declined_intent and stripe.count("create") == 1


def test_moderation_during_an_open_session(api, migrator, members, variant, stripe, worker):
    seller, buyer, moderator = members["seller"], members["buyer"], members["moderator"]
    unpaid_listing = listing(api, migrator, seller, variant)
    unpaid = reserve(api, buyer, unpaid_listing)
    assert drain(worker) == 1
    assert hide(api, moderator, unpaid_listing).status_code == 200
    assert state(migrator, unpaid)["hold"] == "held"
    assert drain(worker) == 1
    released = state(migrator, unpaid)
    assert released["closed_reason"] == "moderated" and released["hold"] == "released"
    assert released["listing"] == "moderated" and stripe.count("expire") == 1
    expect_error(api.get(f"/api/v1/listings/{unpaid_listing}"), 404, "NOT_FOUND")
    page = api.get("/api/v1/listings", params={"variant_id": variant, "sort": "newest", "limit": 50}).json()
    assert str(unpaid_listing) not in {row["id"] for row in page["items"]}

    paid_listing = listing(api, migrator, seller, variant)
    paid = reserve(api, buyer, paid_listing)
    assert drain(worker) == 1
    assert hide(api, moderator, paid_listing).status_code == 200
    stripe.pay(state(migrator, paid)["session_id"])
    assert drain(worker) == 1
    sold = state(migrator, paid)
    assert sold["status"] == "confirmed" and sold["listing"] == "sold" and stripe.count("expire") == 1
    expect_error(hide(api, moderator, paid_listing), 409, "INVALID_STATE")


# Row 8: incorrect evidence ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("case", "code"), [
    ("amount", "amount_mismatch"), ("currency", "amount_mismatch"), ("metadata", "session_mismatch"),
    ("reference", "session_mismatch"), ("intent_amount", "intent_mismatch"), ("intent_metadata", "intent_mismatch"),
    ("intent_currency", "intent_mismatch"), ("expired_but_paid", "payment_contradiction"),
    ("live_mode", "live_mode_object"), ("processing", None),
])
def test_incorrect_evidence_never_confirms_or_releases(
    case, code, api, migrator, runtime, members, variant, stripe, worker,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    session_id, total, other = opened["session_id"], opened["total_minor"], str(uuid4())
    stripe.pay(session_id)
    stripe.tamper(session_id, **{
        "amount": {"amount_total": total + 100},
        "currency": {"currency": "usd"},
        "metadata": {"metadata": {"order_id": other, "attempt_id": other}},
        "reference": {"client_reference_id": other},
        "intent_amount": {"intent": {"amount_received": total - 100}},
        "intent_metadata": {"intent": {"metadata": {"order_id": other, "attempt_id": other}}},
        "intent_currency": {"intent": {"currency": "usd"}},
        "expired_but_paid": {"status": "expired"},
        "live_mode": {"livemode": True},
        "processing": {"payment_status": "unpaid", "intent": {"status": "processing", "amount_received": 0}},
    }[case])
    make_due(migrator, order_id)
    assert drain(worker) == 1
    held = state(migrator, order_id)
    assert held["status"] == "pending_payment" and held["hold"] == "held" and held["listing"] == "active"
    assert held["attempt"] == "open" and held["intent_id"] is None and held["review_code"] == code
    trail = actions(migrator, order_id)
    assert "payment_captured" not in trail and "payment_closed_unpaid" not in trail
    if code is None:
        return
    assert ("payment_incident" if case == "live_mode" else "payment_review") in trail
    assert api.get(f"/api/v1/orders/{order_id}/checkout", headers=members["buyer"].headers).json()["state"] == "review"
    # Operator evidence passes through the same checks.
    if case == "live_mode":
        with pytest.raises(LiveModeObject):
            operator_reconcile(runtime, stripe, order_id, session_id, apply=True, operator="synthetic-operator")
    else:
        report = operator_reconcile(runtime, stripe, order_id, session_id, apply=True, operator="synthetic-operator")
        assert report["result"] == ("session_not_for_order" if case == "metadata" else "review")
    assert outcome(state(migrator, order_id)) == outcome(held)


# Pause, configuration and live-mode refusal --------------------------------------------------------------------------


def test_paused_checkout_keeps_replays_reads_cancellation_webhooks_and_reconciliation(
    settings, migrator, members, variant, stripe, worker,
):
    buyer = members["buyer"]
    with TestClient(create_app(settings)) as accepting:
        listing_id = listing(accepting, migrator, members["seller"], variant)
        body, key = body_for(accepting, buyer, listing_id), uuid4()
        order_id = UUID(post_checkout(accepting, buyer, body, key).json()["id"])
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]

    with TestClient(create_app(replace(settings, checkout_paused=True))) as paused:
        other = listing(paused, migrator, members["seller"], variant)
        fresh = body_for(paused, buyer, other)
        new_key = uuid4()
        expect_error(post_checkout(paused, buyer, fresh, new_key), 503, "SERVICE_UNAVAILABLE")
        assert count(migrator, "SELECT count(*) FROM collectvault.idempotency_keys WHERE key = :key", key=new_key) == 0
        replay = post_checkout(paused, buyer, body, key)
        assert replay.status_code == 200 and replay.json()["id"] == str(order_id)
        assert paused.get(f"/api/v1/orders/{order_id}", headers=buyer.headers).status_code == 200
        assert paused.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()["state"] == "ready"
        assert paused.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers).status_code == 202
        assert drain(worker) == 1
        assert state(migrator, order_id)["closed_reason"] == "buyer_cancelled"
        expired = stripe.event(session_id, "checkout.session.expired")
        assert send(paused, settings, expired).status_code == 204
        assert len(stored_events(migrator, session_id)) == 1
        assert drain(worker) == 1
        assert state(migrator, order_id)["hold"] == "released"
        assert paused.get(f"/api/v1/listings/{other}").json()["availability"] == "available"


def test_unconfigured_checkout_still_serves_earlier_phases(settings, migrator, members, variant):
    buyer = members["buyer"]
    for missing in ({"stripe_secret_key": None, "stripe_webhook_secret": None}, {"stripe_webhook_secret": None}):
        with TestClient(create_app(replace(settings, **missing))) as api:
            assert api.get("/health/ready").status_code == 200
            assert api.get("/api/v1/me", headers=buyer.headers).status_code == 200
            assert api.get("/api/v1/listings").status_code == 200
            listing_id = listing(api, migrator, members["seller"], variant)
            key = uuid4()
            expect_error(post_checkout(api, buyer, body_for(api, buyer, listing_id), key), 503, "SERVICE_UNAVAILABLE")
            assert count(migrator, "SELECT count(*) FROM collectvault.idempotency_keys WHERE key = :key", key=key) == 0
            expect_error(api.post(WEBHOOK, content=b"{}", headers={"Stripe-Signature": "t=1,v1=00"}),
                         503, "SERVICE_UNAVAILABLE")


@pytest.mark.parametrize("prefix", ["sk_live_", "rk_live_"])
def test_live_credentials_are_refused_at_startup(settings, prefix):
    with pytest.raises(LiveStripeKeyRefused), TestClient(
        create_app(replace(settings, stripe_secret_key=f"{prefix}{secrets.token_hex(8)}"))
    ):
        pass


def test_worker_and_recovery_commands_refuse_live_keys_without_network(tmp_path):
    live = f"sk_live_{secrets.token_hex(8)}"
    beat = tmp_path / "beat.json"
    env = os.environ | {"COLLECTVAULT_STRIPE_SECRET_KEY": live, "COLLECTVAULT_WORKER_HEARTBEAT_FILE": str(beat)}
    worker = run_module("app.worker", "--once", env=env)
    assert worker.returncode == 2 and not beat.exists()
    recovery = run_module("scripts.reconcile_checkout", "--order-id", str(uuid4()), "--session-id",
                          "cs_test_synthetic", "--operator", "synthetic-operator", env=env)
    assert recovery.returncode == 1
    assert json.loads(recovery.stdout) == {"result": "refused", "reason": "LiveStripeKeyRefused"}
    malformed = run_module("scripts.reconcile_checkout", "--order-id", str(uuid4()), "--session-id",
                           "cs_live_synthetic", "--operator", "synthetic-operator", env=env)
    assert malformed.returncode == 2
    unset = {key: value for key, value in env.items() if key != "COLLECTVAULT_STRIPE_SECRET_KEY"}
    assert run_module("app.worker", "--once", env=unset).returncode == 2
    for result in (worker, recovery, malformed):
        assert live not in result.stdout + result.stderr


# Database guards and operator views ------------------------------------------------------------------------------------


def test_checkout_tables_are_private_and_transitions_guarded(api, migrator, runtime, members, variant, stripe, worker):
    tables = ("orders", "reservations", "payment_attempts", "idempotency_keys", "stripe_events", "checkout_jobs")
    with migrator.connect() as connection:
        for table in tables:
            for role in ("anon", "authenticated"):
                assert not connection.scalar(
                    text("SELECT has_table_privilege(:role, :table, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')"),
                    {"role": role, "table": f"collectvault.{table}"},
                )
    with runtime.connect() as connection:
        for table in tables:
            assert connection.scalar(text("SELECT has_table_privilege(:t, 'SELECT')"), {"t": f"collectvault.{table}"})
            assert not connection.scalar(text("SELECT has_table_privilege(:t, 'DELETE, TRUNCATE')"),
                                         {"t": f"collectvault.{table}"})
        for table, column in (
            ("orders", "total_minor"), ("orders", "shipping_address"), ("orders", "item_snapshot"),
            ("orders", "buyer_id"), ("orders", "listing_id"), ("reservations", "listing_id"),
            ("reservations", "provider_expires_at"), ("payment_attempts", "stripe_create_params"),
            ("payment_attempts", "stripe_create_key"), ("payment_attempts", "create_until"),
            ("payment_attempts", "order_id"), ("idempotency_keys", "request_sha256"), ("idempotency_keys", "order_id"),
            ("stripe_events", "attempt_id"), ("stripe_events", "session_id"), ("checkout_jobs", "attempt_id"),
        ):
            assert not connection.scalar(
                text("SELECT has_column_privilege(:t, :c, 'UPDATE')"), {"t": f"collectvault.{table}", "c": column},
            ), f"{table}.{column}"

    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    stripe.pay(state(migrator, order_id)["session_id"])
    make_due(migrator, order_id)
    assert drain(worker) == 1
    assert state(migrator, order_id)["status"] == "confirmed"
    for statement, message in (
        ("UPDATE collectvault.orders SET status = 'cancelled', closed_reason = 'expired', confirmed_at = NULL "
         "WHERE id = :id", "terminal order status is final"),
        ("UPDATE collectvault.payment_attempts SET stripe_session_id = 'cs_test_synthetic_other' WHERE order_id = :id",
         "bound Checkout Session is final"),
        ("UPDATE collectvault.payment_attempts SET state = 'open' WHERE order_id = :id", "transition is not allowed"),
        ("UPDATE collectvault.reservations SET status = 'held', closed_at = NULL WHERE order_id = :id",
         "closed hold is final"),
    ):
        with pytest.raises(DBAPIError) as raised, runtime.begin() as connection:
            connection.execute(text(statement), {"id": order_id})
        assert raised.value.orig.sqlstate == "23514" and message in str(raised.value.orig)
    with pytest.raises(DBAPIError) as raised, runtime.begin() as connection:
        connection.execute(text("DELETE FROM collectvault.orders WHERE id = :id"), {"id": order_id})
    assert raised.value.orig.sqlstate == "42501"


def test_status_command_reports_states_without_urls_or_addresses(
    api, settings, migrator, runtime, members, variant, stripe, worker, tmp_path,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]
    assert send(api, settings, stripe.event(session_id, "checkout.session.completed")).status_code == 204
    beat = tmp_path / "beat.json"
    CheckoutWorker(runtime, stripe, heartbeat_path=beat).beat()
    env = os.environ | {"COLLECTVAULT_WORKER_HEARTBEAT_FILE": str(beat)}

    detail = run_module("scripts.checkout_status", "--order-id", str(order_id), env=env)
    assert detail.returncode == 0
    report = json.loads(detail.stdout)
    assert report["status"] == "pending_payment" and report["attempt_state"] == "open"
    assert report["stripe_session_id"] == session_id and report["checkout_url_stored"] is True
    assert report["hold_status"] == "held" and report["listing_status"] == "active" and len(report["events"]) == 1
    summary = run_module("scripts.checkout_status", env=env)
    assert summary.returncode == 0
    totals = json.loads(summary.stdout)
    assert totals["held_reservations"] >= 1 and 0 <= totals["worker_heartbeat_age_seconds"] < 60
    assert run_module("scripts.checkout_status", "--order-id", str(uuid4()), env=env).returncode == 2
    for output in (detail.stdout, summary.stdout):
        for secret in ("https://", "Test Lane", "Synthetic Buyer", "whsec_", "sk_test_"):
            assert secret not in output
