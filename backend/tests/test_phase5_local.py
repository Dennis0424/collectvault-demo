"""Phase 5 order lists, shipment, the N1/N2 reconciliation fixes and account names on disposable PostgreSQL
with local Auth.

Stripe is replaced by the deterministic stand-in in tests/stripe_standin.py. Every provider outcome here is
stand-in evidence. Races use independent database sessions: one holds the listing row lock while the
competing requests queue behind it.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.integrations.stripe_gateway import FrozenCreate, MalformedProviderObject
from app.main import create_app
from app.modules.checkout.reconcile import operator_reconcile, run_job
from app.modules.payments import jobs
from app.worker import CheckoutWorker
from stripe_standin import SimulatedCrash, gate
from test_auth import auth_fixture, expect_error  # noqa: F401 - auth_fixture is a fixture
from test_local import verified_member
from test_phase4_local import (  # noqa: F401 - fixtures shared with the Phase 4 suite, including the autouse queue
    ADDRESS, LEASE, Member, actions, api, crashing, drain, hide, holding_listing, listing, make_due, migrator, park,
    past_create_cutoff, quiet_queue, reserve, run_module, run_sql, runtime, send, settings, state, stripe, variant,
    wait_for_waiters, worker,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_PHASE5") != "1",
    reason="requires a disposable stack: local Auth and PostgreSQL migrated to head with the demo catalogue",
)
ORDERS, SELLER_ORDERS = "/api/v1/orders", "/api/v1/seller/orders"
SUMMARY_KEYS = {"id", "listing_id", "status", "item", "totals", "fulfilment_status", "closed_reason", "created_at"}
ROLES = ("seller", "buyer", "other_seller", "member", "moderator", "pager_seller", "pager_buyer")
OPERATOR = "synthetic-operator"


@pytest.fixture(scope="module")
def members(settings, migrator):
    people = {}
    with TestClient(create_app(settings)) as client, httpx.Client(timeout=5, trust_env=False) as http:
        for role in ROLES:
            subject, token = verified_member(http, settings.supabase_public_key)
            headers = {"Authorization": f"Bearer {token}"}
            assert client.get("/api/v1/me", headers=headers).status_code == 200
            run_sql(
                migrator, "UPDATE collectvault.users SET display_name = :name, is_moderator = :moderator WHERE id = :id",
                id=subject, name=f"Phase 5 {role}", moderator=role == "moderator",
            )
            people[role] = Member(UUID(subject), headers)
    return people


# Helpers -----------------------------------------------------------------------------------------------------------


def confirmed(api, migrator, stripe, worker, members, variant, *, seller="seller", buyer="buyer", price=600,
              condition="NM") -> UUID:
    """A paid order, confirmed by the worker from stand-in evidence."""
    order_id = reserve(api, members[buyer], listing(api, migrator, members[seller], variant, price=price,
                                                    condition=condition))
    park(migrator, order_id)
    assert drain(worker) == 1
    stripe.pay(state(migrator, order_id)["session_id"])
    make_due(migrator, order_id)
    assert drain(worker) == 1
    assert state(migrator, order_id)["status"] == "confirmed"
    return order_id


def ship(client, member, order_id, body=None):
    headers = member.headers if member is not None else {}
    return client.post(f"/api/v1/orders/{order_id}/ship", headers=headers, json={} if body is None else body)


def all_pages(client, member, path, limit=50) -> list[dict]:
    items, cursor = [], None
    while True:
        params = {"limit": limit} | ({"cursor": cursor} if cursor else {})
        response = client.get(path, headers=member.headers, params=params)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        page = response.json()
        assert set(page) == {"items", "next_cursor"} and len(page["items"]) <= limit
        items += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return items


def ids(items) -> list[UUID]:
    return [UUID(item["id"]) for item in items]


def shipment(migrator, order_id) -> dict:
    with migrator.connect() as connection:
        return dict(connection.execute(text(
            "SELECT shipped_at, tracking_reference, updated_at FROM collectvault.orders WHERE id = :id"
        ), {"id": order_id}).mappings().one())


def audits(migrator, order_id, action) -> list[dict]:
    with migrator.connect() as connection:
        return list(connection.scalars(text(
            "SELECT details FROM collectvault.audit_events WHERE target_type = 'order' AND target_id = :id "
            "AND action = :action ORDER BY created_at, id"
        ), {"id": order_id, "action": action}))


def stray_session(stripe, attempt_id) -> str:
    """A second session with the attempt's exact parameters, made outside CollectVault under another key."""
    key = f"collectvault-checkout-{attempt_id}"
    _, api_version, body = next(entry for entry in stripe.create_bodies if entry[0] == key)
    request = FrozenCreate(api_version, tuple(parse_qsl(body.decode(), keep_blank_values=True)))
    return stripe.create_session(request, f"synthetic-stray-{uuid4()}").id


def notify(api, settings, stripe, session_id, kind):
    assert send(api, settings, stripe.event(session_id, f"checkout.session.{kind}")).status_code == 204


def retrieved(stripe, session_id) -> bool:
    return ("retrieve", session_id) in stripe.calls


def checkout_state(api, buyer, order_id) -> dict:
    return api.get(f"/api/v1/orders/{order_id}/checkout", headers=buyer.headers).json()


# CV-08 and CV-02: order lists and the access matrix -----------------------------------------------------------------


def test_access_matrix_for_order_lists_detail_and_shipment(api, migrator, members, variant, stripe, worker):
    seller, buyer = members["seller"], members["buyer"]
    sold = confirmed(api, migrator, stripe, worker, members, variant, price=900)
    pending = reserve(api, buyer, listing(api, migrator, seller, variant))
    cancelled = reserve(api, buyer, listing(api, migrator, seller, variant))
    assert api.post(f"/api/v1/orders/{cancelled}/cancel", headers=buyer.headers).status_code == 202
    park(migrator, cancelled)
    assert drain(worker) == 1  # never started, so it closes without Stripe
    assert state(migrator, cancelled)["status"] == "cancelled"

    purchases = all_pages(api, buyer, ORDERS)
    by_id = {UUID(item["id"]): item for item in purchases}
    assert [by_id[order]["status"] for order in (sold, pending, cancelled)] == ["confirmed", "pending_payment", "cancelled"]
    assert by_id[sold]["fulfilment_status"] == "unshipped" and by_id[pending]["fulfilment_status"] is None
    assert by_id[cancelled]["closed_reason"] == "buyer_cancelled" and by_id[pending]["closed_reason"] is None
    order = ids(purchases)
    assert order.index(cancelled) < order.index(pending) < order.index(sold)  # newest first
    assert all(set(item) == SUMMARY_KEYS for item in purchases)
    for private in (ADDRESS["recipient_name"], ADDRESS["line1"], ADDRESS["postal_code"], "checkout_url"):
        assert private not in json.dumps(purchases)
    # The buyer can resume the pending purchase from history.
    assert api.get(f"/api/v1/orders/{pending}/checkout", headers=buyer.headers).status_code == 200

    sales = all_pages(api, seller, SELLER_ORDERS)
    assert sold in ids(sales) and pending not in ids(sales) and cancelled not in ids(sales)
    assert {item["status"] for item in sales} == {"confirmed"} and all(set(item) == SUMMARY_KEYS for item in sales)
    assert ADDRESS["line1"] not in json.dumps(sales)
    for role in ("seller", "other_seller", "member", "moderator"):
        assert not {sold, pending, cancelled} & set(ids(all_pages(api, members[role], ORDERS)))
    for role in ("buyer", "other_seller", "member", "moderator"):
        assert sold not in ids(all_pages(api, members[role], SELLER_ORDERS))
    for path in (ORDERS, SELLER_ORDERS):
        expect_error(api.get(path), 401, "UNAUTHENTICATED")

    expected_detail = {
        sold: {"buyer": 200, "seller": 200},
        pending: {"buyer": 200},
        cancelled: {"buyer": 200},
    }
    for order_id, allowed in expected_detail.items():
        for role in ("buyer", "seller", "other_seller", "member", "moderator"):
            response = api.get(f"/api/v1/orders/{order_id}", headers=members[role].headers)
            if role in allowed:
                assert response.status_code == 200 and response.json()["shipping_address"] == ADDRESS
            else:
                expect_error(response, 404, "NOT_FOUND")
        expect_error(api.get(f"/api/v1/orders/{order_id}"), 401, "UNAUTHENTICATED")

    expect_error(ship(api, buyer, sold, {"tracking_reference": "BUYER-1"}), 403, "FORBIDDEN")
    for role in ("other_seller", "member", "moderator"):
        expect_error(ship(api, members[role], sold, {"tracking_reference": "OTHER-1"}), 404, "NOT_FOUND")
    expect_error(ship(api, None, sold), 401, "UNAUTHENTICATED")
    for order_id in (pending, cancelled, uuid4()):
        expect_error(ship(api, seller, order_id), 404, "NOT_FOUND")
    expect_error(ship(api, buyer, pending), 403, "FORBIDDEN")
    assert api.post("/api/v1/orders/not-a-uuid/ship", headers=seller.headers, json={}).status_code == 422
    assert shipment(migrator, sold)["shipped_at"] is None

    shipped = ship(api, seller, sold, {"tracking_reference": "DEMO-1001"})
    assert shipped.status_code == 200 and shipped.headers["cache-control"] == "no-store"
    assert shipped.json()["shipping_address"] == ADDRESS  # the seller's detail carries the delivery details
    buyer_view = api.get(f"/api/v1/orders/{sold}", headers=buyer.headers).json()
    assert buyer_view["fulfilment_status"] == "shipped" and buyer_view["tracking_reference"] == "DEMO-1001"
    listed = next(item for item in all_pages(api, buyer, ORDERS) if item["id"] == str(sold))
    assert listed["fulfilment_status"] == "shipped" and "DEMO-1001" not in json.dumps(listed)


def test_lists_sort_newest_first_page_by_keyset_and_scope_cursors(api, migrator, members, variant, stripe, worker):
    buyer, seller = members["pager_buyer"], members["pager_seller"]
    placed = [
        confirmed(api, migrator, stripe, worker, members, variant, seller="pager_seller", buyer="pager_buyer")
        for _ in range(4)
    ]
    placed.append(reserve(api, buyer, listing(api, migrator, seller, variant)))  # pending: a purchase, not a sale
    # Two orders share a creation time, so the ID tie-breaker decides their order.
    run_sql(migrator, (
        "UPDATE collectvault.orders SET created_at = (SELECT created_at FROM collectvault.orders WHERE id = :a) "
        "WHERE id = :b"
    ), a=placed[1], b=placed[2])
    with migrator.connect() as connection:
        purchases = list(connection.scalars(text(
            "SELECT id FROM collectvault.orders WHERE buyer_id = :id ORDER BY created_at DESC, id DESC"
        ), {"id": buyer.id}))
        sales = list(connection.scalars(text(
            "SELECT id FROM collectvault.orders WHERE seller_id = :id AND status = 'confirmed' "
            "ORDER BY created_at DESC, id DESC"
        ), {"id": seller.id}))
    assert sorted(purchases) == sorted(placed) and sorted(sales) == sorted(placed[:4])
    tied = [order for order in purchases if order in (placed[1], placed[2])]
    assert tied == sorted(tied, reverse=True)
    for limit in (1, 2, 3, 50):
        assert ids(all_pages(api, buyer, ORDERS, limit)) == purchases
    for limit in (1, 3, 50):
        assert ids(all_pages(api, seller, SELLER_ORDERS, limit)) == sales

    first = api.get(ORDERS, headers=buyer.headers, params={"limit": 2}).json()
    cursor = first["next_cursor"]
    second = api.get(ORDERS, headers=buyer.headers, params={"limit": 2, "cursor": cursor}).json()
    assert api.get(ORDERS, headers=buyer.headers, params={"limit": 2, "cursor": cursor}).json() == second
    # A purchase made after the first page is newer than the cursor: no repeat and no shift.
    newer = reserve(api, buyer, listing(api, migrator, seller, variant))
    after = api.get(ORDERS, headers=buyer.headers, params={"limit": 2, "cursor": cursor}).json()
    assert after == second and newer not in ids(after["items"])
    assert not set(ids(first["items"])) & set(ids(after["items"]))

    sale_cursor = api.get(SELLER_ORDERS, headers=seller.headers, params={"limit": 1}).json()["next_cursor"]
    listing_cursor = api.get("/api/v1/seller/listings", headers=seller.headers, params={"limit": 1}).json()["next_cursor"]
    assert sale_cursor and listing_cursor
    tampered = cursor[:-1] + ("0" if cursor[-1] != "0" else "1")
    for response in (
        api.get(ORDERS, headers=members["member"].headers, params={"cursor": cursor}),  # another caller
        api.get(SELLER_ORDERS, headers=buyer.headers, params={"cursor": cursor}),  # another list, same caller
        api.get(ORDERS, headers=seller.headers, params={"cursor": sale_cursor}),
        api.get(SELLER_ORDERS, headers=members["other_seller"].headers, params={"cursor": sale_cursor}),
        api.get(SELLER_ORDERS, headers=seller.headers, params={"cursor": listing_cursor}),  # another resource
        api.get(ORDERS, headers=buyer.headers, params={"cursor": tampered}),
        api.get(ORDERS, headers=buyer.headers, params={"cursor": "not-a-cursor"}),
    ):
        expect_error(response, 400, "INVALID_CURSOR")
    for params in ({"limit": 0}, {"limit": 51}, {"limit": "many"}, {"status": "confirmed"}):
        for path in (ORDERS, SELLER_ORDERS):
            response = api.get(path, headers=buyer.headers, params=params)
            assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_FAILED"


# CV-08: shipment -------------------------------------------------------------------------------------------------------


def test_ship_once_replay_the_same_reference_and_conflict_on_another(api, migrator, runtime, members, variant, stripe,
                                                                     worker):
    seller, buyer = members["seller"], members["buyer"]
    order_id = confirmed(api, migrator, stripe, worker, members, variant)
    path = f"/api/v1/orders/{order_id}/ship"
    for body in (
        {"tracking_reference": ""}, {"tracking_reference": "   "}, {"tracking_reference": "x" * 81},
        {"tracking_reference": None}, {"tracking_reference": "DEMO\n1"}, {"tracking_reference": 42},
        {"tracking_reference": "DEMO-1", "carrier": "synthetic"}, [],
    ):
        response = api.post(path, headers=seller.headers, json=body)
        assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_FAILED"
    assert api.post(path, headers=seller.headers).status_code == 422  # send {} to ship without a reference
    assert shipment(migrator, order_id)["shipped_at"] is None

    first = ship(api, seller, order_id, {"tracking_reference": "  DEMO-5001 "})
    assert first.status_code == 200
    detail = first.json()
    assert detail["status"] == "confirmed" and detail["fulfilment_status"] == "shipped"
    assert detail["tracking_reference"] == "DEMO-5001" and detail["shipped_at"] and detail["confirmed_at"]
    stored = shipment(migrator, order_id)
    assert stored["tracking_reference"] == "DEMO-5001"

    replay = ship(api, seller, order_id, {"tracking_reference": "DEMO-5001\t"})
    assert replay.status_code == 200 and replay.json() == detail
    assert shipment(migrator, order_id) == stored  # no second write, not even updated_at
    for different in ({"tracking_reference": "DEMO-5002"}, {"tracking_reference": "demo-5001"}, {}):
        expect_error(ship(api, seller, order_id, different), 409, "INVALID_STATE")
    assert shipment(migrator, order_id) == stored
    assert api.get(f"/api/v1/orders/{order_id}", headers=buyer.headers).json() == detail
    expect_error(api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers), 409, "INVALID_STATE")

    plain = confirmed(api, migrator, stripe, worker, members, variant)
    shipped = ship(api, seller, plain, {})
    assert shipped.status_code == 200 and shipped.json()["tracking_reference"] is None
    assert shipped.json()["fulfilment_status"] == "shipped"
    assert ship(api, seller, plain, {}).json() == shipped.json()
    expect_error(ship(api, seller, plain, {"tracking_reference": "LATE-1"}), 409, "INVALID_STATE")

    # The database keeps shipment details final even for a direct write.
    with pytest.raises(DBAPIError) as raised, runtime.begin() as connection:
        connection.execute(text("UPDATE collectvault.orders SET tracking_reference = 'X' WHERE id = :id"), {"id": plain})
    assert raised.value.orig.sqlstate == "23514" and "Shipment details are final" in str(raised.value.orig)


def race_shipments(settings, migrator, seller, order_id, references):
    """Queue two shipment requests from separate API instances behind a held listing lock, then release it."""
    with TestClient(create_app(settings)) as first, TestClient(create_app(settings)) as second:
        listing_id = state(migrator, order_id)["listing_id"]
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            with holding_listing(migrator, listing_id):
                futures = [
                    pool.submit(ship, client, seller, order_id, {"tracking_reference": reference})
                    for client, reference in zip((first, second), references)
                ]
                wait_for_waiters(migrator, 2)
            return [future.result(timeout=15) for future in futures]
        finally:
            pool.shutdown()


def test_two_shipment_submissions_commit_exactly_one(api, settings, migrator, members, variant, stripe, worker):
    seller = members["seller"]
    order_id = confirmed(api, migrator, stripe, worker, members, variant)
    responses = race_shipments(settings, migrator, seller, order_id, ("RACE-A", "RACE-B"))
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response for response in responses if response.status_code == 200).json()
    expect_error(next(response for response in responses if response.status_code == 409), 409, "INVALID_STATE")
    stored = shipment(migrator, order_id)
    assert stored["tracking_reference"] == winner["tracking_reference"] in ("RACE-A", "RACE-B")
    assert api.get(f"/api/v1/orders/{order_id}", headers=members["buyer"].headers).json() == winner

    same = confirmed(api, migrator, stripe, worker, members, variant)
    responses = race_shipments(settings, migrator, seller, same, ("RACE-SAME", "  RACE-SAME"))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert shipment(migrator, same)["tracking_reference"] == "RACE-SAME"


def test_n10_shipment_replay_waits_for_the_order_row_lock(api, migrator, members, variant, stripe, worker):
    seller = members["seller"]
    order_id = confirmed(api, migrator, stripe, worker, members, variant)
    body = {"tracking_reference": "DEMO-LOCK"}
    first = ship(api, seller, order_id, body)
    assert first.status_code == 200
    # A replay never writes, so an implicit lock from an UPDATE cannot satisfy this check.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with migrator.begin() as connection:
            connection.execute(text("SELECT id FROM collectvault.orders WHERE id = :id FOR UPDATE"), {"id": order_id})
            replay = pool.submit(ship, api, seller, order_id, body)
            wait_for_waiters(migrator, 1, timeout=3)
            assert not replay.done()
        assert replay.result(timeout=5).json() == first.json()


# CV-08: the order snapshot does not follow later catalogue or listing changes -----------------------------------------


def test_order_snapshot_survives_catalogue_and_listing_changes(api, migrator, members, variant, stripe, worker):
    seller, buyer = members["seller"], members["buyer"]
    order_id = confirmed(api, migrator, stripe, worker, members, variant, price=1350, condition="LP")
    listing_id = state(migrator, order_id)["listing_id"]
    before = api.get(f"/api/v1/orders/{order_id}", headers=buyer.headers).json()
    assert api.get(f"/api/v1/orders/{order_id}", headers=seller.headers).json() == before
    assert before["item"]["condition"] == "LP" and before["item"]["variant_id"] == variant
    assert before["totals"] == {"currency": "MYR", "subtotal_minor": 1350, "shipping_minor": 800, "tax_minor": 0,
                                "total_minor": 2150}
    assert before["shipping_address"] == ADDRESS
    listed_before = next(item for item in all_pages(api, buyer, ORDERS) if item["id"] == str(order_id))
    with migrator.connect() as connection:
        original = connection.execute(text(
            "SELECT ci.id AS item_id, ci.name AS card_name, cs.id AS set_id, cs.name AS set_name, v.rarity "
            "FROM collectvault.item_variants v JOIN collectvault.catalog_items ci ON ci.id = v.catalog_item_id "
            "JOIN collectvault.card_sets cs ON cs.id = ci.set_id WHERE v.id = :id"
        ), {"id": variant}).mappings().one()
    assert before["item"]["card_name"] == original["card_name"] and before["item"]["set_name"] == original["set_name"]
    try:
        run_sql(migrator, "UPDATE collectvault.catalog_items SET name = 'Synthetic Revised Card' WHERE id = :id",
                id=original["item_id"])
        run_sql(migrator, "UPDATE collectvault.card_sets SET name = 'Synthetic Revised Set' WHERE id = :id",
                id=original["set_id"])
        run_sql(migrator, "UPDATE collectvault.item_variants SET rarity = 'Synthetic Rarity' WHERE id = :id", id=variant)
        managed = api.get(f"/api/v1/seller/listings/{listing_id}", headers=seller.headers).json()
        assert managed["status"] == "sold"
        expect_error(api.patch(f"/api/v1/seller/listings/{listing_id}", headers=seller.headers,
                               json={"expected_version": managed["version"], "price_minor": 9900}), 409, "INVALID_STATE")
        # Even a direct change to the sold listing row does not reach the order.
        run_sql(migrator, "UPDATE collectvault.listings SET price_minor = 9900, condition = 'DMG', "
                          "description = 'Changed after sale' WHERE id = :id", id=listing_id)
        later = listing(api, migrator, seller, variant, price=4200, condition="NM")
        assert api.get(f"/api/v1/catalog/variants/{variant}").json()["card_name"] == "Synthetic Revised Card"
        assert api.get(f"/api/v1/listings/{later}").json()["variant"]["set"]["name"] == "Synthetic Revised Set"

        for role in ("buyer", "seller"):
            assert api.get(f"/api/v1/orders/{order_id}", headers=members[role].headers).json() == before
        assert next(item for item in all_pages(api, buyer, ORDERS) if item["id"] == str(order_id)) == listed_before
        assert next(item for item in all_pages(api, seller, SELLER_ORDERS) if item["id"] == str(order_id)) == listed_before
        shipped = ship(api, seller, order_id, {"tracking_reference": "SNAP-1"}).json()
        for field in ("item", "totals", "shipping_address", "listing_id", "created_at", "confirmed_at"):
            assert shipped[field] == before[field]
    finally:
        run_sql(migrator, "UPDATE collectvault.catalog_items SET name = :name WHERE id = :id",
                name=original["card_name"], id=original["item_id"])
        run_sql(migrator, "UPDATE collectvault.card_sets SET name = :name WHERE id = :id",
                name=original["set_name"], id=original["set_id"])
        run_sql(migrator, "UPDATE collectvault.item_variants SET rarity = :rarity WHERE id = :id",
                rarity=original["rarity"], id=variant)


# Finding N1: conflicting Checkout Sessions -------------------------------------------------------------------------------


def session_before_marker(migrator, stripe, attempt_id, kind):
    with migrator.connect() as connection:
        params = connection.scalar(text(
            "SELECT stripe_create_params FROM collectvault.payment_attempts WHERE id = :id"
        ), {"id": attempt_id})
    session = stripe.create_session(
        FrozenCreate(params["api_version"], tuple(map(tuple, params["form"]))), f"synthetic-stray-{uuid4()}",
    )
    (stripe.pay if kind == "completed" else stripe.expire_now)(session.id)
    return session.id


@pytest.mark.parametrize(("trigger", "session_kinds", "code"), [
    ("cancel", ("completed",), "session_before_marker"),
    ("cancel", ("expired",), "session_before_marker"),
    ("cutoff", ("expired", "completed"), "conflicting_session"),
    ("start", ("expired",), "session_before_marker"),
])
def test_n7_linked_sessions_keep_an_unstarted_attempt_held(
    api, settings, migrator, members, variant, stripe, worker, trigger, session_kinds, code,
):
    buyer = members["buyer"]
    listing_id = listing(api, migrator, members["seller"], variant)
    order_id = reserve(api, buyer, listing_id)
    attempt_id = state(migrator, order_id)["attempt_id"]
    for kind in session_kinds:
        notify(api, settings, stripe, session_before_marker(migrator, stripe, attempt_id, kind), kind)

    if trigger == "cancel":
        assert api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers).status_code == 202
    elif trigger == "cutoff":
        past_create_cutoff(migrator, order_id)
    assert drain(worker) == 1

    held = state(migrator, order_id)
    assert (held["status"], held["hold"], held["attempt"]) == ("pending_payment", "held", "unstarted")
    assert held["review_code"] == code and not held["marker"]
    assert stripe.count("create") == len(session_kinds)
    assert "payment_closed_unpaid" not in actions(migrator, order_id)
    assert checkout_state(api, buyer, order_id)["state"] == "review"
    expect_error(api.get(f"/api/v1/listings/{listing_id}/quote", headers=members["member"].headers),
                 409, "LISTING_UNAVAILABLE")


def test_n7_a_notification_received_while_the_worker_waits_for_the_listing_blocks_release(
    api, settings, migrator, members, variant, stripe, worker,
):
    buyer = members["buyer"]
    listing_id = listing(api, migrator, members["seller"], variant)
    order_id = reserve(api, buyer, listing_id)
    attempt_id = state(migrator, order_id)["attempt_id"]
    session_id = session_before_marker(migrator, stripe, attempt_id, "expired")
    assert api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers).status_code == 202
    with ThreadPoolExecutor(max_workers=1) as pool:
        with holding_listing(migrator, listing_id):
            run = pool.submit(drain, worker)
            wait_for_waiters(migrator, 1, timeout=3)
            notify(api, settings, stripe, session_id, "expired")
        assert run.result(timeout=10) >= 1
    held = state(migrator, order_id)
    assert (held["status"], held["hold"], held["review_code"]) == (
        "pending_payment", "held", "session_before_marker",
    )


def test_n1_conflicting_sessions_keep_the_hold_until_the_operator_settles_every_one(
    api, settings, migrator, runtime, members, variant, stripe, worker,
):
    buyer = members["buyer"]
    listing_id = listing(api, migrator, members["seller"], variant)
    order_id = reserve(api, buyer, listing_id)
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    bound = opened["session_id"]
    stray = stray_session(stripe, opened["attempt_id"])
    stripe.expire_now(stray)
    notify(api, settings, stripe, stray, "expired")
    stripe.expire_now(bound)
    notify(api, settings, stripe, bound, "expired")
    assert drain(worker) >= 1

    held = state(migrator, order_id)
    assert held["status"] == "pending_payment" and held["hold"] == "held" and held["parked"]
    assert held["review_code"] == "conflicting_session" and held["session_id"] == bound
    assert retrieved(stripe, bound) and retrieved(stripe, stray)  # every candidate is read
    assert "payment_closed_unpaid" not in actions(migrator, order_id)
    view = checkout_state(api, buyer, order_id)
    assert view["state"] == "review" and view["checkout_url"] is None
    expect_error(api.get(f"/api/v1/listings/{listing_id}/quote", headers=members["member"].headers),
                 409, "LISTING_UNAVAILABLE")
    notify(api, settings, stripe, bound, "expired")  # a further wake changes nothing
    drain(worker)
    assert state(migrator, order_id)["hold"] == "held"

    dry = operator_reconcile(runtime, stripe, order_id, stray, apply=False, operator=OPERATOR)
    assert dry["result"] == "dry_run" and dry["conflict"] is True
    assert {item["session_id"]: item["money"] for item in dry["sessions"]} == {
        bound: "closed_unpaid", stray: "closed_unpaid",
    }
    assert "https://" not in json.dumps(dry) and state(migrator, order_id)["hold"] == "held"
    assert reported_review(order_id)["order_status"] == "pending_payment"
    applied = operator_reconcile(runtime, stripe, order_id, stray, apply=True, operator=OPERATOR)
    assert applied["result"] == "released"
    released = state(migrator, order_id)
    assert released["status"] == "cancelled" and released["closed_reason"] == "expired"
    assert released["hold"] == "released" and released["session_id"] == bound
    assert released["review_code"] == "conflicting_session"  # kept as the incident record
    report = reported_review(order_id)
    assert (report["order_status"], report["review_code"]) == ("cancelled", "conflicting_session")
    (closed,) = audits(migrator, order_id, "payment_closed_unpaid")
    assert closed["basis"] == "verified_unpaid_every_session" and closed["other_session_ids"] == [stray]
    assert closed["source"] == "operator" and "operator_reconciliation" in actions(migrator, order_id)
    assert api.get(f"/api/v1/listings/{listing_id}").json()["availability"] == "available"


def reported_review(order_id):
    status = run_module("scripts.checkout_status")
    assert status.returncode == 0
    return next(row for row in json.loads(status.stdout)["review"] if row["order_id"] == str(order_id))


def test_n1_a_paid_extra_session_never_ends_in_a_release(api, settings, migrator, runtime, members, variant, stripe,
                                                         worker):
    buyer = members["buyer"]
    listing_id = listing(api, migrator, members["seller"], variant)
    order_id = reserve(api, buyer, listing_id)
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    bound = opened["session_id"]
    stray = stray_session(stripe, opened["attempt_id"])
    stripe.pay(stray)
    notify(api, settings, stripe, stray, "completed")
    stripe.expire_now(bound)
    notify(api, settings, stripe, bound, "expired")
    assert drain(worker) >= 1

    held = state(migrator, order_id)
    assert held["status"] == "pending_payment" and held["hold"] == "held" and held["parked"]
    assert held["review_code"] == "stray_session_paid" and held["intent_id"] is None
    assert any(item["review_code"] == "stray_session_paid" and item["session_id"] == stray
               for item in audits(migrator, order_id, "payment_incident"))
    for named in (stray, bound):
        result = operator_reconcile(runtime, stripe, order_id, named, apply=True, operator=OPERATOR)
        assert result["result"] == "review" and result["conflict"] is True
        assert state(migrator, order_id)["hold"] == "held"
    # The runbook retires the listing through moderation. The hold still stays.
    assert hide(api, members["moderator"], listing_id).status_code == 200
    drain(worker)
    after = state(migrator, order_id)
    assert after["status"] == "pending_payment" and after["hold"] == "held" and after["listing"] == "moderated"
    assert after["cancel_request_reason"] == "moderated" and "payment_closed_unpaid" not in actions(migrator, order_id)
    assert checkout_state(api, buyer, order_id)["state"] == "review"


def test_n10_conflict_review_cannot_replace_the_higher_ranked_paid_incident(
    api, settings, migrator, members, variant, stripe, worker,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    bound, stray = opened["session_id"], stray_session(stripe, opened["attempt_id"])
    stripe.pay(stray)
    notify(api, settings, stripe, stray, "completed")
    assert drain(worker) == 1
    assert reported_review(order_id)["review_code"] == "stray_session_paid"

    # A later poll notices the conflict again, but the provider is unavailable before any paid read.
    stripe.inject("retrieve", "timeout_before")
    notify(api, settings, stripe, bound, "completed")
    assert drain(worker) == 1
    assert reported_review(order_id)["review_code"] == "stray_session_paid"
    assert [entry["review_code"] for entry in audits(migrator, order_id, "payment_review")] == ["conflicting_session"]


def test_n1_a_verified_payment_on_the_bound_session_confirms_once_and_records_the_other(
    api, settings, migrator, members, variant, stripe, worker,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    bound = opened["session_id"]
    stray = stray_session(stripe, opened["attempt_id"])
    stripe.expire_now(stray)
    notify(api, settings, stripe, stray, "expired")
    stripe.pay(bound)
    notify(api, settings, stripe, bound, "completed")
    assert drain(worker) >= 1

    done = state(migrator, order_id)
    assert done["status"] == "confirmed" and done["hold"] == "consumed" and done["listing"] == "sold"
    assert done["review_code"] == "conflicting_session" and retrieved(stripe, stray)
    assert actions(migrator, order_id).count("payment_captured") == 1
    incidents = [item for item in audits(migrator, order_id, "payment_incident") if item["session_id"] == stray]
    assert incidents and incidents[0]["evidence"] == "closed_unpaid"
    notify(api, settings, stripe, bound, "completed")
    notify(api, settings, stripe, stray, "expired")
    drain(worker)
    again = state(migrator, order_id)
    assert (again["status"], again["hold"], again["listing"]) == ("confirmed", "consumed", "sold")
    assert actions(migrator, order_id).count("payment_captured") == 1


def test_n1_unbound_candidates_are_all_read_and_the_operator_binds_one(
    api, settings, migrator, runtime, members, variant, stripe, worker, crashing,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    stripe.inject("create", "crash_after")
    with pytest.raises(SimulatedCrash):
        crashing.run_once()
    first = next(iter(stripe.sessions))
    second = stray_session(stripe, state(migrator, order_id)["attempt_id"])
    for session_id in (first, second):
        stripe.expire_now(session_id)
        notify(api, settings, stripe, session_id, "expired")
    time.sleep(LEASE + 0.2)
    assert drain(worker) >= 1
    held = state(migrator, order_id)
    assert held["status"] == "pending_payment" and held["hold"] == "held" and held["session_id"] is None
    assert held["review_code"] == "conflicting_session" and held["parked"]
    assert retrieved(stripe, first) and retrieved(stripe, second) and stripe.count("create") == 2

    applied = operator_reconcile(runtime, stripe, order_id, first, apply=True, operator=OPERATOR)
    assert applied["result"] == "released" and applied["conflict"] is True
    closed = state(migrator, order_id)
    assert closed["session_id"] == first and closed["status"] == "cancelled" and closed["hold"] == "released"


def test_n1_a_session_linked_while_the_worker_reads_still_blocks_the_release(
    api, settings, migrator, members, variant, stripe, worker,
):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    opened = state(migrator, order_id)
    bound = opened["session_id"]
    stray = stray_session(stripe, opened["attempt_id"])
    stripe.expire_now(stray)
    stripe.expire_now(bound)
    # The worker reads the expired bound session. The other session's notification is stored before it commits.
    stripe.inject("retrieve", ("after", lambda: notify(api, settings, stripe, stray, "expired")))
    notify(api, settings, stripe, bound, "expired")
    assert drain(worker) >= 1
    held = state(migrator, order_id)
    assert held["status"] == "pending_payment" and held["hold"] == "held"
    assert held["review_code"] == "conflicting_session" and retrieved(stripe, stray)
    assert "payment_closed_unpaid" not in actions(migrator, order_id)


# Finding N2: overlapping workers and Stripe's in-progress reply ----------------------------------------------------------


def malformed_retrieve():
    raise MalformedProviderObject("malformed_provider_object")


@pytest.mark.parametrize(("fault", "code"), [
    (malformed_retrieve, "malformed_provider_object"),
    ("reject:invalid_request_error", "provider_rejected"),
])
@pytest.mark.parametrize("recovery", ["poll", "operator"])
def test_n8_verified_read_restores_the_payment_link(
    api, migrator, runtime, members, variant, stripe, worker, fault, code, recovery,
):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    session_id = state(migrator, order_id)["session_id"]
    ready = checkout_state(api, buyer, order_id)
    assert ready["state"] == "ready" and ready["checkout_url"]

    stripe.inject("retrieve", fault)
    make_due(migrator, order_id)
    assert drain(worker) == 1
    reviewing = state(migrator, order_id)
    assert reviewing["review_code"] == code and reviewing["hold"] == "held"
    assert checkout_state(api, buyer, order_id)["state"] == "review"
    assert checkout_state(api, buyer, order_id)["checkout_url"] is None

    if recovery == "poll":
        assert reviewing["run_after"] is not None  # The next scheduled read can recover on its own.
        make_due(migrator, order_id)
        assert drain(worker) == 1
    else:
        report = operator_reconcile(runtime, stripe, order_id, session_id, apply=True, operator=OPERATOR)
        assert report["result"] == "open"
    assert checkout_state(api, buyer, order_id) == ready
    recovered = state(migrator, order_id)
    assert (recovered["review_code"], recovered["hold"], recovered["session_id"]) == (None, "held", session_id)


def test_n2_a_same_key_create_still_in_progress_is_retried_not_rejected(api, migrator, runtime, members, variant,
                                                                         stripe):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    attempt_id = state(migrator, order_id)["attempt_id"]
    wait, entered, release = gate()
    stripe.inject("create", ("in_progress", wait))
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        first = pool.submit(run_job, runtime, stripe, attempt_id)  # Stripe is still executing this create
        assert entered.wait(10)
        # A second worker that believes it owns the job sends the same create with the same key.
        second = run_job(runtime, stripe, attempt_id)
        assert stripe.in_progress_replies == 1
        assert second.failed and second.error_code == "stripe_idempotency_key_in_use"
        assert second.delay is not None and second.delay <= 10  # retried soon, inside the create window
        during = state(migrator, order_id)
        assert during["review_code"] is None and during["attempt"] == "creating"
    finally:
        release.set()
        first.result(timeout=15)
        pool.shutdown()
    bound = state(migrator, order_id)
    assert bound["attempt"] == "open" and bound["review_code"] is None and bound["session_id"]
    assert len(stripe.sessions) == 1 and len(set(stripe.create_bodies)) == 1
    view = checkout_state(api, buyer, order_id)
    assert view["state"] == "ready" and view["checkout_url"]
    assert "payment_review" not in actions(migrator, order_id)


def test_n2_a_verified_bind_clears_a_rejection_left_by_an_in_progress_reply(
    api, migrator, runtime, members, variant, stripe, crashing,
):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    stripe.inject("create", "crash_after")
    with pytest.raises(SimulatedCrash):
        crashing.run_once()
    session_id = next(iter(stripe.sessions))
    # What the Phase 4 worker recorded for an in-progress 409: a rejection review, with the job parked.
    run_sql(migrator, "UPDATE collectvault.payment_attempts SET review_code = 'create_rejected' WHERE order_id = :id",
            id=order_id)
    park(migrator)
    assert checkout_state(api, buyer, order_id)["state"] == "review"
    applied = operator_reconcile(runtime, stripe, order_id, session_id, apply=True, operator=OPERATOR)
    assert applied["result"] == "bound"
    row = state(migrator, order_id)
    assert row["attempt"] == "open" and row["session_id"] == session_id and row["review_code"] is None
    assert checkout_state(api, buyer, order_id)["state"] == "ready"


def test_n2_a_live_worker_keeps_its_lease_while_stripe_is_slow(api, migrator, runtime, members, variant, stripe):
    order_id = reserve(api, members["buyer"], listing(api, migrator, members["seller"], variant))
    slow = CheckoutWorker(runtime, stripe, lease_seconds=LEASE, idle_seconds=0)
    other = CheckoutWorker(runtime, stripe, lease_seconds=LEASE, idle_seconds=0)
    wait, entered, release = gate()
    stripe.inject("create", ("in_progress", wait))
    pool = ThreadPoolExecutor(max_workers=1)
    taken = []
    try:
        working = pool.submit(slow.run_once)
        assert entered.wait(10)
        deadline = time.monotonic() + 3 * LEASE
        while time.monotonic() < deadline:
            taken.append(other.run_once())
            time.sleep(0.2)
    finally:
        release.set()
        assert working.result(timeout=15) == 1
        pool.shutdown()
    assert set(taken) == {0}  # three lease periods later the job still belongs to the slow worker
    row = state(migrator, order_id)
    assert row["attempt"] == "open" and row["review_code"] is None and not row["leased"]
    assert stripe.count("create") == 1 and stripe.in_progress_replies == 0


def test_n2_a_worker_that_lost_its_lease_makes_no_further_provider_call(api, migrator, runtime, members, variant,
                                                                         stripe, worker):
    buyer = members["buyer"]
    order_id = reserve(api, buyer, listing(api, migrator, members["seller"], variant))
    assert drain(worker) == 1
    assert api.post(f"/api/v1/orders/{order_id}/cancel", headers=buyer.headers).status_code == 202
    frozen = CheckoutWorker(runtime, stripe, lease_seconds=LEASE, idle_seconds=0, renew=False)
    wait, entered, release = gate()
    stripe.inject("retrieve", wait)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        stalled = pool.submit(frozen.run_once)
        assert entered.wait(10)
        time.sleep(LEASE + 0.3)  # the frozen process cannot renew, so its lease lapses
        (successor,) = jobs.lease_due(runtime, limit=5, lease_seconds=30)
    finally:
        release.set()
        assert stalled.result(timeout=15) == 1
        pool.shutdown()
    assert stripe.count("expire") == 0  # it stopped before asking Stripe to expire the session
    row = state(migrator, order_id)
    assert row["status"] == "pending_payment" and row["hold"] == "held" and row["leased"]
    assert jobs.complete(runtime, successor, delay=0)
    assert drain(worker) == 1
    closed = state(migrator, order_id)
    assert closed["closed_reason"] == "buyer_cancelled" and closed["hold"] == "released"
    assert stripe.count("expire") == 1


# Demo summary -------------------------------------------------------------------------------------------------------------


def test_status_summary_counts_stored_rows_without_private_values(api, migrator, members, variant, stripe, worker,
                                                                    tmp_path):
    order_id = confirmed(api, migrator, stripe, worker, members, variant)
    assert ship(api, members["seller"], order_id, {"tracking_reference": "STATUS-REF-77"}).status_code == 200
    env = os.environ | {"COLLECTVAULT_WORKER_HEARTBEAT_FILE": str(tmp_path / "beat.json")}
    summary = run_module("scripts.checkout_status", env=env)
    assert summary.returncode == 0
    demo = json.loads(summary.stdout)["demo"]
    with migrator.connect() as connection:
        def scalar(statement):
            return connection.scalar(text(statement))

        statuses = dict(connection.execute(text(
            "SELECT status, count(*) FROM collectvault.orders GROUP BY status")).all())
        reasons = dict(connection.execute(text(
            "SELECT closed_reason, count(*) FROM collectvault.orders WHERE closed_reason IS NOT NULL "
            "GROUP BY closed_reason")).all())
        expected = {
            "checkout_starts": scalar("SELECT count(*) FROM collectvault.orders"),
            "confirmed_orders": statuses.get("confirmed", 0),
            "shipped_orders": scalar(
                "SELECT count(*) FROM collectvault.orders WHERE status = 'confirmed' AND shipped_at IS NOT NULL"),
            "unshipped_confirmed_orders": scalar(
                "SELECT count(*) FROM collectvault.orders WHERE status = 'confirmed' AND shipped_at IS NULL"),
            "held_reservations": scalar("SELECT count(*) FROM collectvault.reservations WHERE status = 'held'"),
            "holds_past_provider_expiry": scalar(
                "SELECT count(*) FROM collectvault.reservations WHERE status = 'held' "
                "AND provider_expires_at < clock_timestamp()"),
        }
        reviews = scalar("SELECT count(*) FROM collectvault.payment_attempts WHERE review_code IS NOT NULL")
    assert {key: demo[key] for key in expected} == expected
    assert demo["orders_by_status"] == {status: statuses.get(status, 0)
                                        for status in ("pending_payment", "confirmed", "cancelled")}
    assert demo["closed_reasons"] == {reason: reasons.get(reason, 0)
                                      for reason in ("buyer_cancelled", "moderated", "expired", "setup_timeout")}
    assert demo["shipped_orders"] >= 1
    cases = demo["review_cases"]
    assert cases["pending_orders"] + cases["terminal_orders"] == sum(cases["by_code"].values()) == reviews
    assert demo["held_reservations"] == 0 or demo["oldest_hold_age_seconds"] >= 0

    detail = run_module("scripts.checkout_status", "--order-id", str(order_id), env=env)
    report = json.loads(detail.stdout)
    assert report["shipped_at"] and report["tracking_reference_stored"] is True
    for output in (summary.stdout, detail.stdout):
        for private in ("STATUS-REF-77", "https://", ADDRESS["line1"], ADDRESS["recipient_name"], "whsec_", "sk_test_"):
            assert private not in output


# PATCH /me: a member's own display name (API_SPEC "Public discovery and account") ------------------------------------

ME = "/api/v1/me"
NAME_COLUMNS = {"display_name": True, "updated_at": True, "id": False, "status": False, "is_moderator": False,
                "created_at": False}


def newcomer(api, settings) -> Member:
    """A fresh verified member with the generated name, so other tests' names stay as they are."""
    with httpx.Client(timeout=5, trust_env=False) as http:
        subject, token = verified_member(http, settings.supabase_public_key)
    member = Member(UUID(subject), {"Authorization": f"Bearer {token}"})
    assert api.get(ME, headers=member.headers).json()["display_name"].startswith("Collector ")
    return member


def account_row(migrator, member) -> dict:
    with migrator.connect() as connection:
        return dict(connection.execute(text(
            "SELECT display_name, status, is_moderator, created_at, updated_at FROM collectvault.users WHERE id = :id"
        ), {"id": member.id}).mappings().one())


def rename(client, member, body):
    return client.patch(ME, headers=member.headers if member is not None else {}, json=body)


def expect_fields(response, *paths):
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_FAILED" and response.headers["x-request-id"] == error["request_id"]
    assert [field["path"] for field in error["details"]["fields"]] == list(paths)


def seller_name(api, listing_id) -> str:
    """What a guest sees on the public listing."""
    response = api.get(f"/api/v1/listings/{listing_id}")
    assert response.status_code == 200
    return response.json()["seller_display_name"]


def test_member_renames_themselves_and_their_listings_show_it_at_once(api, settings, migrator, variant):
    seller = newcomer(api, settings)
    listing_id = listing(api, migrator, seller, variant)
    assert seller_name(api, listing_id).startswith("Collector ")
    before = account_row(migrator, seller)

    response = rename(api, seller, {"display_name": "  Synthetic Card Shop\t"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store" and response.headers["x-request-id"]
    assert response.json() == {"id": str(seller.id), "display_name": "Synthetic Card Shop", "is_moderator": False}
    assert api.get(ME, headers=seller.headers).json() == response.json()
    assert seller_name(api, listing_id) == "Synthetic Card Shop"
    page = api.get("/api/v1/listings", params={"variant_id": str(variant), "limit": 50}).json()
    assert {item["id"]: item["seller_display_name"] for item in page["items"]}[str(listing_id)] == "Synthetic Card Shop"

    after = account_row(migrator, seller)
    assert after["display_name"] == "Synthetic Card Shop" and after["updated_at"] > before["updated_at"]
    assert {key: after[key] for key in ("status", "is_moderator", "created_at")} == {
        key: before[key] for key in ("status", "is_moderator", "created_at")}

    again = rename(api, seller, {"display_name": "Synthetic Card Shop"})
    assert again.status_code == 200 and again.json() == response.json()


def test_name_boundaries_and_refusals_leave_the_account_unchanged(api, settings, migrator):
    member = newcomer(api, settings)
    for sent, stored in (
        ("N" * 60, "N" * 60), (f"  {'N' * 60}  ", "N" * 60), ("名" * 60, "名" * 60), ("A", "A"),
        ("Ñame 名前 ✓ #1", "Ñame 名前 ✓ #1"),
    ):
        response = rename(api, member, {"display_name": sent})
        assert response.status_code == 200 and response.json()["display_name"] == stored
        assert account_row(migrator, member)["display_name"] == stored

    unchanged = account_row(migrator, member)
    for body, path in (
        ({"display_name": ""}, "body.display_name"),
        ({"display_name": "   "}, "body.display_name"),
        ({"display_name": "N" * 61}, "body.display_name"),
        ({"display_name": "名" * 61}, "body.display_name"),
        ({"display_name": None}, "body.display_name"),
        ({"display_name": 12345}, "body.display_name"),
        ({"display_name": "Line\nbreak"}, "body.display_name"),
        ({"display_name": "Bell\x07"}, "body.display_name"),
        ({}, "body.display_name"),
        ({"display_name": "Valid", "is_moderator": True}, "body.is_moderator"),
        ({"display_name": "Valid", "status": "disabled"}, "body.status"),
        ({"display_name": "Valid", "id": str(uuid4())}, "body.id"),
        (["Valid"], "body"),
    ):
        expect_fields(rename(api, member, body), path)
    expect_fields(api.patch(ME, headers=member.headers), "body")
    assert account_row(migrator, member) == unchanged


def test_guests_and_bad_tokens_cannot_rename(api):
    for headers, body in (({}, {"display_name": "Guest"}), ({}, {"unknown": 1}),
                          ({"Authorization": "Bearer not-a-token"}, {"display_name": "Forged"})):
        response = api.patch(ME, headers=headers, json=body)
        expect_error(response, 401, "UNAUTHENTICATED")
        assert response.headers["www-authenticate"] == "Bearer"


def test_disabled_or_unverified_accounts_cannot_rename(api, settings, migrator, runtime, auth_fixture):
    from app.errors import ApiError
    from app.modules.accounts.service import Account, rename_account

    member = newcomer(api, settings)
    run_sql(migrator, "UPDATE collectvault.users SET status = 'disabled' WHERE id = :id", id=member.id)
    disabled = account_row(migrator, member)
    expect_error(rename(api, member, {"display_name": "Disabled rename"}), 403, "ACCOUNT_DISABLED")
    # Disabled after the sign-in check: the write itself matches only an active row.
    with pytest.raises(ApiError) as refused:
        rename_account(runtime, Account(id=member.id, display_name="Signed in", is_moderator=False), "Late rename")
    assert (refused.value.status, refused.value.code) == (403, "ACCOUNT_DISABLED")
    assert account_row(migrator, member) == disabled

    transport, token, _ = auth_fixture  # the provider reports the email as unconfirmed
    value = token(iss=settings.supabase_issuer)
    subject = UUID(jwt.decode(value, options={"verify_signature": False})["sub"])
    with TestClient(create_app(settings, auth_transport=transport)) as client:
        expect_error(client.patch(ME, headers={"Authorization": f"Bearer {value}"},
                                  json={"display_name": "Unverified"}), 403, "EMAIL_UNVERIFIED")
    with migrator.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM collectvault.users WHERE id = :id"), {"id": subject}) == 0


def holding_account(migrator, member):
    """An independent session holds one account row lock until the block exits."""
    connection = migrator.connect()
    transaction = connection.begin()
    connection.execute(text("SELECT 1 FROM collectvault.users WHERE id = :id FOR UPDATE"), {"id": member.id})
    return connection, transaction


def test_two_members_rename_independently_and_cannot_touch_each_other(api, settings, migrator, variant):
    first, second = newcomer(api, settings), newcomer(api, settings)
    first_listing, second_listing = listing(api, migrator, first, variant), listing(api, migrator, second, variant)

    # The first member's row is locked by another session: their rename waits, the second member's does not.
    connection, transaction = holding_account(migrator, first)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        with TestClient(create_app(settings)) as other:
            waiting = pool.submit(rename, other, first, {"display_name": "First Synthetic Seller"})
            wait_for_waiters(migrator, 1)
            done = rename(api, second, {"display_name": "Second Synthetic Seller"})
            assert done.status_code == 200 and not waiting.done()
            transaction.rollback()
            assert waiting.result(timeout=15).json()["display_name"] == "First Synthetic Seller"
    finally:
        connection.close()
        pool.shutdown()

    assert api.get(ME, headers=first.headers).json()["display_name"] == "First Synthetic Seller"
    assert api.get(ME, headers=second.headers).json()["display_name"] == "Second Synthetic Seller"
    assert seller_name(api, first_listing) == "First Synthetic Seller"
    assert seller_name(api, second_listing) == "Second Synthetic Seller"

    # There is no way to name another member: the route takes no ID and refuses one in the body.
    second_row = account_row(migrator, second)
    expect_fields(rename(api, first, {"display_name": "Hijack", "id": str(second.id)}), "body.id")
    assert rename(api, first, {"display_name": "First Again"}).status_code == 200
    assert account_row(migrator, second) == second_row
    assert seller_name(api, second_listing) == "Second Synthetic Seller"


def test_renaming_keeps_the_moderator_flag_and_never_grants_it(api, migrator, members):
    for role, flag in (("moderator", True), ("member", False)):
        person = members[role]
        before = account_row(migrator, person)
        try:
            response = rename(api, person, {"display_name": f"Renamed {role}", "is_moderator": not flag})
            expect_fields(response, "body.is_moderator")
            response = rename(api, person, {"display_name": f"Renamed {role}"})
            assert response.status_code == 200 and response.json()["is_moderator"] is flag
            assert account_row(migrator, person)["is_moderator"] is flag
        finally:
            run_sql(migrator, "UPDATE collectvault.users SET display_name = :name WHERE id = :id",
                    id=person.id, name=before["display_name"])


def test_runtime_login_can_change_only_the_name_on_an_account(runtime, migrator, members):
    member = members["member"]
    before = account_row(migrator, member)
    with runtime.connect() as connection:
        for column, allowed in NAME_COLUMNS.items():
            assert connection.scalar(text("SELECT has_column_privilege('collectvault.users', :c, 'UPDATE')"),
                                     {"c": column}) is allowed, column
        assert not connection.scalar(text("SELECT has_table_privilege('collectvault.users', 'DELETE, TRUNCATE')"))
    for statement in (
        "UPDATE collectvault.users SET is_moderator = true WHERE id = :id",
        "UPDATE collectvault.users SET status = 'disabled' WHERE id = :id",
        "UPDATE collectvault.users SET id = gen_random_uuid() WHERE id = :id",
        "DELETE FROM collectvault.users WHERE id = :id",
    ):
        with pytest.raises(DBAPIError) as denied:
            run_sql(runtime, statement, id=member.id)
        assert denied.value.orig.sqlstate == "42501"
    assert account_row(migrator, member) == before
