"""Hosted mode on disposable PostgreSQL with synthetic Auth, Storage signing and no uploads."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import PhotoLimits
from app.main import create_app
from test_auth import auth_fixture, expect_error  # noqa: F401
from test_phase4_local import (  # noqa: F401
    Member, api, body_for, listing, members, migrator, post_checkout, quiet_queue, run_sql, settings, variant,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_PHASE5") != "1", reason="requires disposable PostgreSQL and local fixtures",
)


@pytest.fixture
def hosted(settings, auth_fixture, monkeypatch):
    transport, token, identity = auth_fixture
    identity["email_confirmed_at"] = "2026-01-01T00:00:00+00:00"
    monkeypatch.setenv("COLLECTVAULT_CURSOR_SECRET", "synthetic-shared-signing-key-for-tests")
    config = replace(
        settings, hosted_sandbox=True, web_origin="https://web.example.test",
        supabase_url="https://auth.example.test", supabase_issuer="https://auth.example.test/auth/v1",
        photo_limits=PhotoLimits(signed_per_minute=2),
    )
    access_token = token(iss=config.supabase_issuer)
    subject = jwt.decode(access_token, options={"verify_signature": False})["sub"]
    buyer = Member(UUID(subject), {"Authorization": f"Bearer {access_token}"})
    calls = []

    def sign(request):
        assert request.method == "POST" and "/object/sign/" in request.url.path
        paths = json.loads(request.content)["paths"]
        calls.extend(paths)
        return httpx.Response(200, json=[
            {"path": path, "signedURL": f"/object/sign/collectvault-listing-photos/{path}?token=synthetic"}
            for path in paths
        ])

    def client():
        return TestClient(create_app(config, auth_transport=transport, storage_transport=httpx.MockTransport(sign)))

    def headers_for(member):
        return {"Authorization": f"Bearer {token(iss=config.supabase_issuer, sub=str(member.id))}"}

    return client, buyer, calls, headers_for


def expect_throttled(response):
    expect_error(response, 429, "RATE_LIMITED")
    assert 1 <= int(response.headers["retry-after"]) <= 60


def test_hosted_checkout_share_limits_and_keep_idempotent_replays(api, hosted, migrator, members, variant):
    client, buyer, _, _ = hosted
    ids = [listing(api, migrator, members["seller"], variant) for _ in range(7)]
    with client() as first, client() as second:
        bodies = [body_for(first, buyer, id) for id in ids]
        original_key = uuid4()
        original = post_checkout(first, buyer, bodies[0], original_key)
        assert original.status_code == 202
        for body in bodies[1:5]:
            assert post_checkout(second, buyer, body).status_code == 202
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(post_checkout, c, buyer, body) for c, body in zip((first, second), bodies[5:])]
            responses = [call.result(timeout=10) for call in calls]
        assert sorted(response.status_code for response in responses) == [202, 429]
        denied = next(i for i, response in enumerate(responses, 5) if response.status_code == 429)
        expect_throttled(responses[denied - 5])
        assert first.get(f"/api/v1/listings/{ids[denied]}").json()["availability"] == "available"
        replay = post_checkout(second, buyer, bodies[0], original_key)
        assert replay.status_code == 200 and replay.json() == original.json()
        expect_error(post_checkout(second, buyer, bodies[1], original_key), 409, "IDEMPOTENCY_KEY_REUSED")

        with migrator.begin() as connection:
            connection.execute(text(
                "UPDATE collectvault.rate_windows SET admitted_at = "
                "ARRAY[clock_timestamp() - interval '61 seconds'] WHERE scope = 'checkout_reserve' AND actor = :buyer"
            ), {"buyer": buyer.id})
        assert post_checkout(second, buyer, bodies[denied]).status_code == 202


def test_hosted_checkout_request_limits_are_separate_and_shared(api, hosted, migrator, members, variant):
    client, buyer, _, _ = hosted
    listing_id = listing(api, migrator, members["seller"], variant)
    with client() as first, client() as second:
        quote = f"/api/v1/listings/{listing_id}/quote"
        body = body_for(first, buyer, listing_id)
        for _ in range(59):
            assert first.get(quote, headers=buyer.headers).status_code == 200
        denied = second.get(quote, headers=buyer.headers | {"Origin": "https://web.example.test"})
        expect_throttled(denied)
        assert denied.headers["access-control-allow-origin"] == "https://web.example.test"
        assert "Retry-After" in denied.headers["access-control-expose-headers"]

        started = post_checkout(first, buyer, body)
        assert started.status_code == 202
        order = started.headers["location"]
        for _ in range(120):
            assert second.get(f"{order}/checkout", headers=buyer.headers).status_code == 200
        expect_throttled(first.get(f"{order}/checkout", headers=buyer.headers))
        for _ in range(12):
            assert first.post(f"{order}/cancel", headers=buyer.headers).status_code == 202
        expect_throttled(second.post(f"{order}/cancel", headers=buyer.headers))
        assert second.get(order, headers=buyer.headers).status_code == 200


def test_failed_new_checkout_submissions_count_and_committed_replays_still_work(
    api, hosted, migrator, members, variant,
):
    client, buyer, _, _ = hosted
    listing_id = listing(api, migrator, members["seller"], variant)
    with client() as first, client() as second:
        body = body_for(first, buyer, listing_id)
        original_key = uuid4()
        original = post_checkout(first, buyer, body, original_key)
        assert original.status_code == 202
        missing = body | {"listing_id": str(uuid4())}
        for _ in range(29):
            expect_error(post_checkout(first, buyer, missing), 404, "NOT_FOUND")
        expect_throttled(post_checkout(second, buyer, missing))
        replay = post_checkout(second, buyer, body, original_key)
        assert replay.status_code == 200 and replay.json() == original.json()


def test_hosted_public_photo_budget_preserves_metadata_and_private_limits(
    api, hosted, settings, migrator, members, variant, request,
):
    client, _, calls, headers_for = hosted
    seller = members["seller"]
    listing_id = listing(api, migrator, seller, variant)
    run_sql(migrator, """
        UPDATE collectvault.rate_windows SET admitted_at = '{}'
        WHERE scope IN ('photo_public', 'photo_private')
    """)
    # This listing has mock signed photos without Storage objects, so hide it after this test.
    request.addfinalizer(lambda: run_sql(
        migrator, "UPDATE collectvault.listings SET status = 'paused' WHERE id = :id", id=listing_id,
    ))
    for position in (1, 2):
        upload_id = uuid4()
        run_sql(migrator, """
            INSERT INTO collectvault.listing_images
            (listing_id, client_upload_id, object_key, position, status, upload_sha256, object_sha256)
            VALUES (:listing_id, :upload_id, :object_key, :position, 'ready', repeat('a', 64), repeat('a', 64))
        """, listing_id=listing_id, upload_id=upload_id, object_key=f"{listing_id}/{upload_id}.jpg", position=position)
    public_list = "/api/v1/listings?limit=1"
    public = f"/api/v1/listings/{listing_id}"
    private = f"/api/v1/seller/listings/{listing_id}"
    headers = headers_for(seller)
    with client() as first, client() as second:
        complete = first.get(public_list)
        assert complete.status_code == 200
        signed = complete.json()["items"][0]
        assert signed["id"] == str(listing_id) and len(signed["photos"]) == 2
        expected = signed | {"photos": []}
        degraded_list = second.get(public_list)
        degraded_detail = second.get(public)
        assert degraded_list.status_code == degraded_detail.status_code == 200
        assert degraded_list.json() == complete.json() | {"items": [expected]}
        assert degraded_detail.json() == expected
        assert degraded_list.headers["cache-control"] == degraded_detail.headers["cache-control"] == "no-store"
        assert len(calls) == 2  # Neither degraded read reached the signing provider.

        managed = second.get(private, headers=headers).json()
        assert len(managed["photos"]) == 2
        expect_throttled(first.get(private, headers=headers))
        expect_throttled(first.patch(private, headers=headers, json={
            "expected_version": managed["version"], "description": "A rejected edit",
        }))
        with migrator.connect() as connection:
            assert connection.scalar(text("SELECT version FROM collectvault.listings WHERE id = :id"),
                                     {"id": listing_id}) == managed["version"]
        assert len(calls) == 4
        local_settings = replace(settings, photo_limits=PhotoLimits(signed_per_minute=1))
        with TestClient(create_app(local_settings, storage_transport=httpx.MockTransport(
            lambda _: pytest.fail("The local signer should reject this batch before calling Storage."),
        ))) as local:
            expect_throttled(local.get(public))
        assert len(calls) == 4
