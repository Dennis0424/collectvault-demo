"""Marketplace operations against disposable local PostgreSQL, Supabase Auth and private Storage."""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from threading import Barrier, Event
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageOps
from sqlalchemy import text

from app.config import PhotoLimits, Settings
from app.db import postgres_engine
from app.integrations.supabase_storage import BUCKET, MAX_PHOTO_BYTES, SupabaseStorage
from app.main import create_app
from test_auth import expect_error
from test_local import AUTH_URL, verified_member

pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_PHASE3_STORAGE") != "1",
    reason="requires the project-local Auth and private Storage plus a disposable Phase 3 database",
)
SELLER = "/api/v1/seller/listings"
PUBLIC = "/api/v1/listings"
ADMIN = "/api/v1/admin/listings"


@pytest.fixture(scope="module")
def settings():
    config = Settings.from_env()
    assert config.supabase_url == AUTH_URL
    if not config.supabase_service_role_key:
        pytest.fail("Supply the local Storage service-role credential.", pytrace=False)
    return config


@pytest.fixture(scope="module")
def migrator(settings):
    database = postgres_engine(os.environ["COLLECTVAULT_MIGRATION_DATABASE_URL"])
    try:
        yield database
    finally:
        database.dispose()


@pytest.fixture(scope="module")
def members(settings, migrator):
    headers = []
    with TestClient(create_app(settings)) as api, httpx.Client(timeout=5, trust_env=False) as http:
        for name in ("Test seller A", "Test seller B", "Test moderator"):
            id, token = verified_member(http, settings.supabase_public_key)
            session = {"Authorization": f"Bearer {token}"}
            assert api.get("/api/v1/me", headers=session).status_code == 200
            with migrator.begin() as connection:
                connection.execute(
                    text("UPDATE collectvault.users SET display_name=:name, is_moderator=:role WHERE id=:id"),
                    {"id": id, "name": name, "role": name == "Test moderator"},
                )
            headers.append((id, session))
    return headers


@pytest.fixture
def api(settings):
    with TestClient(create_app(settings)) as client:
        yield client


def create(api, owner):
    variants = api.get("/api/v1/catalog/variants", params={"q": "025"}).json()["items"]
    printing = next(row for row in variants if row["finish"] == "reverse_holo")
    result = api.post(SELLER, headers=owner, json={
        "variant_id": printing["id"], "condition": "LP", "price_minor": 600, "description": "  Synthetic card  ",
    })
    assert result.status_code == 201
    assert result.headers["cache-control"] == "no-store"
    draft = result.json()
    assert draft["status"] == "draft"
    assert draft["availability"] == "unavailable"
    assert draft["version"] == 1 and draft["photos"] == []
    assert draft["description"] == "Synthetic card"
    return draft


def image_bytes(format="PNG", color="purple", size=(24, 30)):
    output = BytesIO()
    exif = Image.Exif()
    exif[270] = "Synthetic source metadata"
    Image.new("RGB", size, color).save(output, format=format, exif=exif)
    return output.getvalue()


def upload(api, path, owner, raw=None):
    if raw is None:
        raw = image_bytes()
    return api.put(path, headers=owner, files={"file": ("card.bin", raw, "application/octet-stream")})


def version_body(version, **values):
    return {"expected_version": version, **values}


def assert_private_photo(settings, url, *, size=(24, 30), pixels=()):
    parts = urlsplit(url)
    provider = urlsplit(settings.supabase_url)
    assert (parts.scheme, parts.netloc) == (provider.scheme, provider.netloc)
    token = parse_qs(parts.query)["token"][0]
    claims = jwt.decode(token, options={"verify_signature": False})
    remaining = claims["exp"] - time.time()
    assert 0 < remaining <= 300
    bare = parts.path.replace("/object/sign/", "/object/authenticated/")
    public = parts.path.replace("/object/sign/", "/object/public/")
    with httpx.Client(timeout=5, trust_env=False, base_url=settings.supabase_url) as http:
        for inaccessible in (bare, public):
            assert http.get(inaccessible).status_code in (400, 401, 403, 404)
        download = http.get(url)
        assert download.status_code == 200
        assert download.headers["Content-Type"].startswith("image/jpeg")
        with Image.open(BytesIO(download.content)) as photo:
            photo.load()
            assert photo.size == size and photo.format == "JPEG"
            assert not photo.getexif()
            assert "comment" not in photo.info
            assert all(marker == "APP0" for marker, _ in photo.applist)
            for point, color in pixels:
                assert all(abs(actual - expected) <= 12 for actual, expected in zip(
                    photo.getpixel(point), color, strict=True,
                ))
    return bare


def test_cv05_two_sellers_and_moderator(api, settings, migrator, members):
    (alice_id, alice), (_, bob), (moderator_id, moderator) = members
    draft = create(api, alice)
    other = create(api, bob)
    id = draft["id"]
    seller_path, public_path, admin_path = f"{SELLER}/{id}", f"{PUBLIC}/{id}", f"{ADMIN}/{id}"
    image_path = f"{seller_path}/images/{uuid4()}"
    discarded_path = f"{seller_path}/images/{uuid4()}"
    discard = api.delete(discarded_path, headers=alice)
    assert discard.status_code == 204

    assert draft["seller_id"] == alice_id
    assert api.get(PUBLIC, params={"condition": "LP"}).status_code == 200
    expect_error(api.get(public_path), 404, "NOT_FOUND")
    expect_error(api.get(seller_path, headers=bob), 404, "NOT_FOUND")
    expect_error(api.patch(seller_path, headers=bob, json=version_body(1, price_minor=700)), 404, "NOT_FOUND")
    expect_error(upload(api, image_path, bob), 404, "NOT_FOUND")
    expect_error(api.delete(image_path, headers=bob), 404, "NOT_FOUND")
    expect_error(api.get(admin_path, headers=alice), 403, "FORBIDDEN")
    expect_error(api.post(f"{admin_path}/hide", headers=bob, json={"reason": "test"}), 403, "FORBIDDEN")
    expect_error(api.post(f"{admin_path}/hide", headers=moderator, json={"reason": "test"}), 409, "INVALID_STATE")
    expect_error(api.post(f"{seller_path}/publish", headers=alice, json=version_body(1)), 409, "INVALID_STATE")

    result = upload(api, image_path, alice)
    assert result.status_code == 201
    assert result.headers["cache-control"] == "no-store"
    photo_id = result.json()["upload_id"]
    assert result.json()["position"] == 1
    private_path = assert_private_photo(settings, result.json()["url"])
    draft = api.get(seller_path, headers=alice).json()
    assert [item["upload_id"] for item in draft["photos"]] == [photo_id]
    assert draft["version"] == 2
    expect_error(api.get(public_path), 404, "NOT_FOUND")

    own_page = api.get(SELLER, headers=alice, params={"status": "draft", "limit": 1}).json()
    assert own_page["items"][0]["id"] == id
    assert other["id"] not in {row["id"] for row in own_page["items"]}
    expect_error(api.post(f"{seller_path}/publish", headers=alice, json=version_body(1)), 409, "VERSION_CONFLICT")
    published = api.post(f"{seller_path}/publish", headers=alice, json=version_body(2))
    assert published.status_code == 200
    assert published.json()["version"] == 3
    other_path = f"{SELLER}/{other['id']}"
    assert upload(api, f"{other_path}/images/{uuid4()}", bob, image_bytes("WEBP")).status_code == 201
    assert api.post(f"{other_path}/publish", headers=bob, json=version_body(2)).status_code == 200

    result = api.get(public_path)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    public = result.json()
    assert set(public) == {
        "id", "variant", "seller_display_name", "condition", "price_minor", "currency",
        "description", "version", "availability", "photos", "created_at",
    }
    assert public["seller_display_name"] == "Test seller A" and public["availability"] == "available"
    assert_private_photo(settings, public["photos"][0]["url"])

    filters = {"variant_id": draft["variant"]["id"], "condition": "LP"}
    pair = {id, other["id"]}
    for sort in ("price_asc", "price_desc", "newest"):
        first = api.get(PUBLIC, params=filters | {"sort": sort, "limit": 1}).json()
        second = api.get(PUBLIC, params=filters | {"sort": sort, "cursor": first["next_cursor"]}).json()
        filtered = [item["id"] for item in first["items"] + second["items"] if item["id"] in pair]
        assert filtered == ([other["id"], id] if sort == "newest" else sorted(pair, reverse=sort == "price_desc"))
        expect_error(
            api.get(PUBLIC, params=filters | {"sort": sort, "condition": "NM", "cursor": first["next_cursor"]}),
            400, "INVALID_CURSOR",
        )
    matches = api.get(PUBLIC, params=filters | {"q": " ViOLEt ", "set_id": draft["variant"]["set"]["id"]}).json()
    assert pair <= {row["id"] for row in matches["items"]}
    assert api.get(PUBLIC, params=filters | {"q": "Charizard Pikachu"}).json()["items"] == []

    expect_error(api.patch(seller_path, headers=alice, json=version_body(3, condition="NM")), 409, "INVALID_STATE")
    expect_error(api.delete(image_path, headers=alice), 409, "INVALID_STATE")
    expect_error(api.delete(f"{seller_path}/images/{uuid4()}", headers=alice), 409, "INVALID_STATE")
    repeat = api.delete(discarded_path, headers=alice)
    assert repeat.status_code == 204
    expect_error(upload(api, discarded_path, alice), 409, "UPLOAD_ID_REUSED")
    with ThreadPoolExecutor(max_workers=2) as pool:
        edits = list(pool.map(
            lambda price: api.patch(seller_path, headers=alice, json=version_body(3, price_minor=price, description=None)),
            (700, 800),
        ))
    assert sorted(item.status_code for item in edits) == [200, 409]
    expect_error(next(item for item in edits if item.status_code == 409), 409, "VERSION_CONFLICT")
    active = api.get(seller_path, headers=alice).json()
    assert active["version"] == 4 and active["description"] is None
    assert active["price_minor"] in (700, 800) and active["condition"] == "LP"

    # Hide both eligible states. A repeated hide leaves the original reason and version in place.
    assert api.post(f"{other_path}/pause", headers=bob, json=version_body(3)).status_code == 200
    expect_error(api.get(f"{PUBLIC}/{other['id']}"), 404, "NOT_FOUND")
    assert api.patch(other_path, headers=bob, json=version_body(4, condition="NM")).status_code == 200
    assert api.post(f"{ADMIN}/{other['id']}/hide", headers=moderator, json={"reason": "Paused synthetic card"}).status_code == 200
    assert api.get(admin_path, headers=moderator).status_code == 200
    for reason in ("  Synthetic reason  ", "Second request"):
        hidden = api.post(f"{admin_path}/hide", headers=moderator, json={"reason": reason})
        assert hidden.status_code == 200
        assert hidden.json()["version"] == 5 and hidden.json()["status"] == "moderated"
        assert hidden.json()["availability"] == "unavailable"
    hidden_owner = api.get(seller_path, headers=alice)
    assert hidden_owner.status_code == 200
    assert hidden_owner.json()["status"] == "moderated"
    expect_error(api.patch(seller_path, headers=alice, json=version_body(5, price_minor=999)), 409, "INVALID_STATE")
    expect_error(api.get(public_path), 404, "NOT_FOUND")
    after_hide = api.get(PUBLIC, params=filters).json()
    assert pair.isdisjoint({row["id"] for row in after_hide["items"]})
    with migrator.connect() as connection:
        audit = connection.execute(text(
            "SELECT actor_id::text, action, target_type, details FROM collectvault.audit_events WHERE target_id=:id"
        ), {"id": id}).all()
    assert audit == [(moderator_id, "listing_hidden", "listing", {"reason": "Synthetic reason"})]
    # The private object is still present after moderation. An already issued URL retains its short lifetime.
    with httpx.Client(timeout=5, trust_env=False) as http:
        assert http.get(public["photos"][0]["url"]).status_code == 200
        assert http.get(settings.supabase_url + private_path).status_code in (400, 401, 403, 404)


def test_photo_limits_positions_and_ready_replay(api, members):
    _, owner = members[0]
    listing = create(api, owner)
    path = f"{SELLER}/{listing['id']}"
    uploads = [f"{path}/images/{uuid4()}" for _ in range(5)]
    first = uploads[0]
    expect_error(upload(api, first, owner, b"bad image"), 415, "UNSUPPORTED_MEDIA_TYPE")
    expect_error(upload(api, first, owner, b"x" * (MAX_PHOTO_BYTES + 1)), 413, "PAYLOAD_TOO_LARGE")
    expect_error(upload(api, first, owner, b"x" * (MAX_PHOTO_BYTES + 32 * 1024)), 413, "PAYLOAD_TOO_LARGE")
    expect_error(upload(api, first, owner, image_bytes(size=(4001, 4000))), 413, "PAYLOAD_TOO_LARGE")
    malformed = api.put(
        first, headers=owner, files={"wrong": ("test.png", b"x", "image/png")},
    )
    assert malformed.status_code == 422
    result = api.options(first, headers={
        "Origin": "http://127.0.0.1:3000", "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "authorization,content-type",
    })
    assert result.status_code == 200
    assert "PUT" in result.headers["access-control-allow-methods"]

    raw = image_bytes("JPEG")
    for index, endpoint in enumerate(uploads[:4], start=1):
        response = upload(api, endpoint, owner, raw)
        assert response.status_code == 201 and response.json()["position"] == index
    replay = upload(api, first, owner, raw)
    assert replay.status_code == 200 and replay.json()["position"] == 1
    expect_error(upload(api, first, owner, image_bytes(color="orange")), 409, "UPLOAD_ID_REUSED")
    expect_error(upload(api, uploads[4], owner, raw), 409, "INVALID_STATE")
    assert api.get(path, headers=owner).json()["version"] == 5
    for _ in range(2):
        assert api.delete(uploads[1], headers=owner).status_code == 204
    expect_error(upload(api, uploads[1], owner, raw), 409, "UPLOAD_ID_REUSED")
    replacement = upload(api, uploads[4], owner, raw)
    assert replacement.status_code == 201 and replacement.json()["position"] == 2
    row = api.get(path, headers=owner).json()
    assert row["version"] == 7 and [photo["position"] for photo in row["photos"]] == [1, 2, 3, 4]
    for endpoint in (first, *uploads[2:]):
        assert api.delete(endpoint, headers=owner).status_code == 204


def cleanup():
    result = subprocess.run(
        [sys.executable, "-m", "scripts.cleanup_listing_media"], check=False, capture_output=True, text=True,
    )
    if result.returncode:
        pytest.fail("The local cleanup command failed.", pytrace=False)
    return json.loads(result.stdout)


def test_lease_retry_after_storage_commits_and_drops_reply(settings, migrator, members):
    _, owner = members[0]
    raw = image_bytes()
    drop_next_write_response = True
    with httpx.Client(timeout=5, trust_env=False) as provider:
        def transport(request):
            nonlocal drop_next_write_response
            response = provider.send(request)
            if request.method == "POST" and request.url.path.startswith(f"/storage/v1/object/{BUCKET}/"):
                if drop_next_write_response:
                    drop_next_write_response = False
                    assert response.status_code in (200, 201)
                    raise httpx.ReadTimeout("Synthetic lost Storage response")
            return response

        with TestClient(create_app(settings, storage_transport=httpx.MockTransport(transport))) as api:
            listing = create(api, owner)
            upload_id = uuid4()
            path = f"{SELLER}/{listing['id']}"
            image_path = f"{path}/images/{upload_id}"
            expect_error(upload(api, image_path, owner, raw), 503, "SERVICE_UNAVAILABLE")
            assert api.get(path, headers=owner).json()["photos"] == []
            expect_error(upload(api, image_path, owner, raw), 409, "UPLOAD_IN_PROGRESS")
            expect_error(upload(api, image_path, owner, image_bytes(color="green")), 409, "UPLOAD_ID_REUSED")
            expect_error(api.post(f"{path}/publish", headers=owner, json=version_body(1)), 409, "INVALID_STATE")
            with migrator.begin() as connection:
                connection.execute(text(
                    "UPDATE collectvault.listing_images SET lease_until = clock_timestamp() - interval '1 second' "
                    "WHERE listing_id=:id AND client_upload_id=:upload_id"
                ), {"id": listing["id"], "upload_id": upload_id})
            ready = upload(api, image_path, owner, raw)
            assert ready.status_code == 201
            assert_private_photo(settings, ready.json()["url"])
            assert upload(api, image_path, owner, raw).status_code == 200
            assert api.get(path, headers=owner).json()["version"] == 2
            assert api.delete(image_path, headers=owner).status_code == 204


@pytest.mark.parametrize("owner_discard", [False, True], ids=["abandoned-lease", "owner-discard"])
def test_cleanup_catches_late_storage_write_after_retirement(settings, migrator, quota_seller, owner_discard):
    owner = quota_seller
    config = replace(settings, photo_limits=PhotoLimits(retained_per_seller=1))
    entering_storage, complete_write = Event(), Event()
    with httpx.Client(timeout=5, trust_env=False) as provider:
        def transport(request):
            if request.method == "POST" and request.url.path.startswith(f"/storage/v1/object/{BUCKET}/"):
                entering_storage.set()
                if not complete_write.wait(15):
                    raise httpx.ReadTimeout("Synthetic Storage gate timed out")
            return provider.send(request)

        with TestClient(create_app(config, storage_transport=httpx.MockTransport(transport))) as api:
            listing = create(api, owner)
            path = f"{SELLER}/{listing['id']}"
            upload_id = uuid4()
            image_path = f"{path}/images/{upload_id}"
            key = f"{listing['id']}/{upload_id}.jpg"
            next_listing = create(api, owner)["id"]
            replacement = f"{SELLER}/{next_listing}/images/{uuid4()}"
            storage = SupabaseStorage(settings, provider)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(upload, api, image_path, owner)
                try:
                    assert entering_storage.wait(5)
                    expect_error(upload(api, image_path, owner), 409, "UPLOAD_IN_PROGRESS")
                    expect_error(upload(api, replacement, owner), 409, "INVALID_STATE")
                    if owner_discard:
                        discard = api.delete(image_path, headers=owner)
                        assert discard.status_code == 204
                    else:
                        with migrator.begin() as connection:
                            connection.execute(text(
                                "UPDATE collectvault.listing_images "
                                "SET lease_until=clock_timestamp()-interval '1 second', "
                                "created_at=clock_timestamp()-interval '16 minutes' "
                                "WHERE listing_id=:id AND client_upload_id=:upload_id"
                            ), {"id": listing["id"], "upload_id": upload_id})
                    report = cleanup()
                    assert report["failed"] == 0
                    if not owner_discard:
                        assert report["tombstoned"] >= 1
                    assert storage.object_digest(key) is None
                finally:
                    complete_write.set()
                expect_error(future.result(timeout=10), 409, "UPLOAD_ID_REUSED")
            assert storage.object_digest(key) is not None
            report = cleanup()
            assert report["deletion_checked"] >= 1 and report["failed"] == 0
            assert storage.object_digest(key) is None
            assert cleanup()["failed"] == 0
            assert api.get(path, headers=owner).json()["version"] == 1
            expect_error(upload(api, image_path, owner), 409, "UPLOAD_ID_REUSED")
            assert api.delete(image_path, headers=owner).status_code == 204
            assert upload(api, replacement, owner).status_code == 201
            assert api.delete(replacement, headers=owner).status_code == 204
            assert cleanup()["failed"] == 0


def test_private_phase3_database_grants(settings, migrator):
    with migrator.connect() as connection:
        for table in ("listings", "listing_images", "audit_events", "listing_upload_discards"):
            for role in ("anon", "authenticated"):
                assert not connection.scalar(
                    text("SELECT has_table_privilege(:role, :table, 'SELECT, INSERT, UPDATE, DELETE')"),
                    {"role": role, "table": f"collectvault.{table}"},
                )

    runtime = postgres_engine(settings.database_url)
    try:
        with runtime.connect() as connection:
            for table, column in (("listings", "seller_id"), ("listings", "variant_id"), ("listing_images", "object_key")):
                assert not connection.scalar(
                    text("SELECT has_column_privilege(:table, :column, 'UPDATE')"),
                    {"table": f"collectvault.{table}", "column": column},
                )
            assert not connection.scalar(
                text("SELECT has_table_privilege('collectvault.audit_events', 'SELECT, UPDATE, DELETE')")
            )
            assert not connection.scalar(
                text("SELECT has_table_privilege('collectvault.listing_upload_discards', 'UPDATE, DELETE')")
            )
    finally:
        runtime.dispose()


@pytest.fixture
def quota_seller(settings):
    with httpx.Client(timeout=5, trust_env=False) as http:
        _, token = verified_member(http, settings.supabase_public_key)
    return {"Authorization": f"Bearer {token}"}


def expect_limited(response, max_wait):
    expect_error(response, 429, "RATE_LIMITED")
    retry_after = int(response.headers["Retry-After"])
    assert 1 <= retry_after <= max_wait
    return retry_after


def test_seller_photo_capacity_counts_pending_across_listings_and_instances(settings, members, quota_seller):
    config = replace(settings, photo_limits=PhotoLimits(retained_per_seller=1))
    _, other_owner = members[2]
    entering_storage, write = Event(), Event()
    with httpx.Client(timeout=5, trust_env=False) as provider, TestClient(create_app(config)) as other_api:
        owner = quota_seller
        first_path = f"{SELLER}/{create(other_api, owner)['id']}"
        second_path = f"{SELLER}/{create(other_api, owner)['id']}"
        other_path = f"{SELLER}/{create(other_api, other_owner)['id']}"
        first, second, other = (f"{path}/images/{uuid4()}" for path in (first_path, second_path, other_path))

        def transport(request):
            if request.method == "POST" and request.url.path.startswith(f"/storage/v1/object/{BUCKET}/"):
                entering_storage.set()
                if not write.wait(10):
                    raise httpx.ReadTimeout("Synthetic Storage gate timed out")
            return provider.send(request)

        with (
            TestClient(create_app(config, storage_transport=httpx.MockTransport(transport))) as first_api,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            pending = pool.submit(upload, first_api, first, owner)
            try:
                assert entering_storage.wait(5)
                denied = upload(other_api, second, owner)
                expect_error(denied, 409, "INVALID_STATE")
                assert "Retry-After" not in denied.headers
                assert upload(other_api, other, other_owner).status_code == 201
            finally:
                write.set()
            assert pending.result(timeout=10).status_code == 201

        assert upload(other_api, first, owner).status_code == 200
        assert other_api.delete(first, headers=owner).status_code == 204
        # The unclaimed ID remains usable after a slot is freed.
        assert upload(other_api, second, owner).status_code == 201
        assert other_api.delete(second, headers=owner).status_code == 204
        assert other_api.delete(other, headers=other_owner).status_code == 204

        simultaneous = Barrier(2)
        candidates = (f"{first_path}/images/{uuid4()}", f"{second_path}/images/{uuid4()}")

        def try_claim(client, endpoint):
            simultaneous.wait(timeout=5)
            return upload(client, endpoint, owner)

        with TestClient(create_app(config)) as second_api, ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [
                pool.submit(try_claim, client, endpoint)
                for client, endpoint in zip((other_api, second_api), candidates, strict=True)
            ]
            statuses = [attempt.result(timeout=10).status_code for attempt in attempts]
        assert sorted(statuses) == [201, 409]
        assert other_api.delete(candidates[statuses.index(201)], headers=owner).status_code == 204


def test_seller_hourly_quota_survives_removal_and_allows_existing_lease_retry(settings, migrator, quota_seller):
    config = replace(settings, photo_limits=PhotoLimits(new_per_seller_hour=1))
    owner = quota_seller
    lost_write = True
    with httpx.Client(timeout=5, trust_env=False) as provider:
        def transport(request):
            nonlocal lost_write
            response = provider.send(request)
            if lost_write and request.method == "POST" and request.url.path.startswith(f"/storage/v1/object/{BUCKET}/"):
                lost_write = False
                assert response.status_code in (200, 201)
                raise httpx.ReadTimeout("Synthetic lost Storage response")
            return response

        with TestClient(create_app(config, storage_transport=httpx.MockTransport(transport))) as api:
            listing = create(api, owner)["id"]
            upload_id = uuid4()
            first = f"{SELLER}/{listing}/images/{upload_id}"
            second_listing = create(api, owner)["id"]
            second = f"{SELLER}/{second_listing}/images/{uuid4()}"
            expect_error(upload(api, first, owner), 503, "SERVICE_UNAVAILABLE")
            expect_limited(upload(api, second, owner), 3600)

            with migrator.begin() as connection:
                connection.execute(text(
                    "UPDATE collectvault.listing_images SET lease_until=clock_timestamp()-interval '1 second' "
                    "WHERE listing_id=:id AND client_upload_id=:upload_id"
                ), {"id": listing, "upload_id": upload_id})
            assert upload(api, first, owner).status_code == 201
            assert upload(api, first, owner).status_code == 200
            assert api.delete(first, headers=owner).status_code == 204
            expect_limited(upload(api, second, owner), 3600)
            with migrator.begin() as connection:
                connection.execute(text(
                    "UPDATE collectvault.listing_images SET created_at=clock_timestamp()-interval '1 hour' "
                    "WHERE listing_id=:id AND client_upload_id=:upload_id"
                ), {"id": listing, "upload_id": upload_id})
            assert upload(api, second, owner).status_code == 201
            expect_error(upload(api, first, owner), 409, "UPLOAD_ID_REUSED")
            assert api.delete(second, headers=owner).status_code == 204


def test_signing_counts_each_url_and_rejects_without_committing(api, settings, members, quota_seller):
    owner = quota_seller
    _, moderator = members[2]
    listing = create(api, owner)["id"]
    active = f"{SELLER}/{listing}"
    active_photo = f"{active}/images/{uuid4()}"
    assert upload(api, active_photo, owner).status_code == 201
    assert upload(api, f"{active}/images/{uuid4()}", owner).status_code == 201
    assert api.post(f"{active}/publish", headers=owner, json=version_body(3)).status_code == 200
    draft = f"{SELLER}/{create(api, owner)['id']}"
    removable = f"{draft}/images/{uuid4()}"
    fresh = f"{draft}/images/{uuid4()}"
    assert upload(api, removable, owner).status_code == 201

    config = replace(settings, photo_limits=PhotoLimits(signed_per_minute=3))
    now = 100.0
    signed_counts = []
    with httpx.Client(timeout=5, trust_env=False) as provider:
        def transport(request):
            if request.method == "POST" and request.url.path == f"/storage/v1/object/sign/{BUCKET}":
                signed_counts.append(len(json.loads(request.content)["paths"]))
            return provider.send(request)

        with TestClient(create_app(
            config, storage_transport=httpx.MockTransport(transport), signing_clock=lambda: now,
        )) as limited:
            public = limited.get(PUBLIC, params={"limit": 1})
            assert public.status_code == 200
            assert len(public.json()["items"][0]["photos"]) == 2
            assert expect_limited(limited.get(f"{PUBLIC}/{listing}"), 60) == 60

            # The public and authenticated budgets are independent. Authenticated browse and replay share a budget.
            managed = limited.get(SELLER, headers=owner, params={"status": "active"})
            assert managed.status_code == 200 and len(managed.json()["items"][0]["photos"]) == 2
            assert upload(limited, active_photo, owner).status_code == 200
            expect_limited(upload(limited, active_photo, owner), 60)
            expect_limited(upload(limited, fresh, owner), 60)
            expect_limited(limited.patch(active, headers=owner, json=version_body(4, price_minor=700)), 60)
            expect_limited(
                limited.post(f"{ADMIN}/{listing}/hide", headers=moderator, json={"reason": "Synthetic quota test"}), 60,
            )
            observed = api.get(active, headers=owner).json()
            assert (observed["status"], observed["version"], observed["price_minor"]) == ("active", 4, 600)
            assert limited.delete(removable, headers=owner).status_code == 204
            assert limited.get(draft, headers=owner).status_code == 200
            assert cleanup()["failed"] == 0
            assert signed_counts == [2, 2, 1]

            now += 59.25
            retry = limited.get(f"{PUBLIC}/{listing}", headers={"Origin": settings.web_origin})
            assert expect_limited(retry, 1) == 1
            assert "Retry-After" in retry.headers["Access-Control-Expose-Headers"]
            now += 0.75
            assert limited.get(f"{PUBLIC}/{listing}").status_code == 200
            assert upload(limited, fresh, owner).status_code == 201
            assert upload(limited, active_photo, owner).status_code == 200
            assert signed_counts == [2, 2, 1, 2, 1, 1]

    assert api.post(
        f"{ADMIN}/{listing}/hide", headers=moderator, json={"reason": "Synthetic quota test"},
    ).status_code == 200
    assert api.delete(fresh, headers=owner).status_code == 204
    assert cleanup()["failed"] == 0


def test_signed_jpeg_keeps_orientation_and_transparency_without_source_metadata(api, settings, quota_seller):
    owner = quota_seller
    listing = create(api, owner)["id"]
    prefix = f"{SELLER}/{listing}/images"
    jpeg = BytesIO()
    exif = Image.Exif()
    exif[274] = 6  # Rotate clockwise by 90 degrees.
    exif[270] = "Synthetic EXIF description"
    comment = b"Synthetic JPEG comment"
    with Image.new("RGB", (48, 32), (200, 20, 20)) as marked:
        marked.paste((20, 20, 200), (24, 0, 48, 32))
        marked.save(jpeg, format="JPEG", exif=exif, comment=comment)
    with Image.open(BytesIO(jpeg.getvalue())) as original:
        assert original.info["comment"] == comment and original.getexif()[274] == 6

    rotated = f"{prefix}/{uuid4()}"
    result = upload(api, rotated, owner, jpeg.getvalue())
    assert result.status_code == 201
    assert_private_photo(
        settings, result.json()["url"], size=(32, 48),
        pixels=(((16, 8), (200, 20, 20)), ((16, 40), (20, 20, 200))),
    )
    assert api.delete(rotated, headers=owner).status_code == 204

    transparent = BytesIO()
    with Image.new("RGBA", (48, 32), (0, 200, 0, 0)) as marked:
        marked.paste((200, 20, 20, 255), (24, 0, 48, 32))
        marked.save(transparent, format="PNG")
    flattened = f"{prefix}/{uuid4()}"
    result = upload(api, flattened, owner, transparent.getvalue())
    assert result.status_code == 201
    assert_private_photo(
        settings, result.json()["url"], size=(48, 32),
        pixels=(((8, 16), (255, 255, 255)), ((40, 16), (200, 20, 20))),
    )
    assert api.delete(flattened, headers=owner).status_code == 204


def test_owner_discard_during_decode_retires_unseen_id_without_charging_quota(
    settings, members, quota_seller, monkeypatch,
):
    owner = quota_seller
    _, other = members[1]
    config = replace(settings, photo_limits=PhotoLimits(retained_per_seller=1, new_per_seller_hour=1))
    decoding, finish_decode = Event(), Event()
    transpose = ImageOps.exif_transpose

    def wait_for_discard(*args, **kwargs):
        decoding.set()
        if not finish_decode.wait(10):
            raise RuntimeError("Synthetic decode barrier timed out")
        return transpose(*args, **kwargs)

    monkeypatch.setattr(ImageOps, "exif_transpose", wait_for_discard)
    with TestClient(create_app(config)) as api, ThreadPoolExecutor(max_workers=1) as pool:
        first = create(api, owner)["id"]
        second = create(api, owner)["id"]
        upload_id = uuid4()
        retired = f"{SELLER}/{first}/images/{upload_id}"
        unseen = f"{SELLER}/{first}/images/{uuid4()}"
        expect_error(api.delete(retired, headers=other), 404, "NOT_FOUND")
        expect_error(api.delete(f"{SELLER}/{uuid4()}/images/{upload_id}", headers=owner), 404, "NOT_FOUND")

        sending = pool.submit(upload, api, retired, owner)
        try:
            assert decoding.wait(5), "The upload must reach decoding before discard."
            for path in (retired, retired, unseen):
                discard = api.delete(path, headers=owner)
                assert discard.status_code == 204
        finally:
            finish_decode.set()

        expect_error(sending.result(timeout=10), 409, "UPLOAD_ID_REUSED")
        with TestClient(create_app(config)) as restarted:
            expect_error(upload(restarted, retired, owner), 409, "UPLOAD_ID_REUSED")
            expect_error(upload(restarted, unseen, owner), 409, "UPLOAD_ID_REUSED")
        listing = api.get(f"{SELLER}/{first}", headers=owner).json()
        assert listing["photos"] == [] and listing["version"] == 1
        # The same UUID on a different listing is independent, and neither discard consumed the only quota slot.
        replacement = f"{SELLER}/{second}/images/{upload_id}"
        assert upload(api, replacement, owner).status_code == 201
        assert api.delete(replacement, headers=owner).status_code == 204
