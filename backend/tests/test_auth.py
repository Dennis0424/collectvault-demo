import json
import os
import time
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.db import postgres_engine
from app.main import create_app


ISSUER = "http://127.0.0.1:54321/auth/v1"
UNUSED_DB_URL = "postgresql://127.0.0.1:1/postgres"


@pytest.fixture
def auth_fixture():
    subject = uuid4()
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    public_key.update(kid="local-test-key", alg="ES256", use="sig")
    provider = {"status": 200, "email_confirmed_at": None, "key_calls": 0}

    def reply(request):
        if request.url.path.endswith("/jwks.json"):
            provider["key_calls"] += 1
            return httpx.Response(200, json={"keys": [public_key]})
        assert request.url.path == "/auth/v1/user"
        return httpx.Response(
            provider["status"],
            json={"id": str(subject), "email_confirmed_at": provider["email_confirmed_at"]},
        )

    def token(*, key_id="local-test-key", signing_key=private_key, **claims):
        payload = {"sub": str(subject), "iss": ISSUER, "aud": "authenticated", "exp": int(time.time()) + 60}
        return jwt.encode(payload | claims, signing_key, algorithm="ES256", headers={"kid": key_id})

    return httpx.MockTransport(reply), token, provider


def expect_error(response, status, code):
    assert response.status_code == status
    error = response.json()["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert error["code"] == code
    assert error["details"] == {}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"] == error["request_id"]


def test_live_without_database_and_ready_requires_it():
    app = create_app(Settings(UNUSED_DB_URL, "http://127.0.0.1:54321", ISSUER, "test-public-key"))
    with TestClient(app) as client:
        assert client.get("/health/live").json() == {"status": "ok"}
        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert ready.headers["x-request-id"] == ready.json()["error"]["request_id"]


def test_invalid_credentials_are_denied_before_database_access(auth_fixture):
    transport, token, provider = auth_fixture
    app = create_app(
        Settings(UNUSED_DB_URL, "http://127.0.0.1:54321", ISSUER, "test-public-key"),
        auth_transport=transport,
    )
    foreign_key = ec.generate_private_key(ec.SECP256R1())
    with TestClient(app) as client:
        guest = client.get("/api/v1/me")
        expect_error(guest, 401, "UNAUTHENTICATED")
        assert guest.headers["www-authenticate"] == "Bearer"
        for value in (
            "not-a-jwt",
            token(exp=int(time.time()) - 10),
            token(nbf=int(time.time()) + 60),
            token(aud="another-audience"),
            token(sub="not-a-uuid"),
            token(iss="https://other-project.example/auth/v1"),
            token(signing_key=foreign_key),
            token(key_id="unknown-signing-key"),
            token(key_id="another-unknown-key"),
        ):
            expect_error(
                client.get("/api/v1/me", headers={"Authorization": f"Bearer {value}"}),
                401,
                "UNAUTHENTICATED",
            )
    assert provider["key_calls"] == 1


@pytest.mark.parametrize(
    ("provider_status", "expected_status", "code"),
    [(200, 403, "EMAIL_UNVERIFIED"), (503, 503, "SERVICE_UNAVAILABLE")],
)
def test_unverified_or_unavailable_provider_cannot_create_account(auth_fixture, provider_status, expected_status, code):
    if os.environ.get("COLLECTVAULT_TEST_LOCAL") != "1":
        pytest.skip("requires the disposable migrated local database")
    settings = Settings.from_env()
    transport, token, provider = auth_fixture
    provider["status"] = provider_status

    value = token(iss=settings.supabase_issuer)
    subject = jwt.decode(value, options={"verify_signature": False})["sub"]
    app = create_app(settings, auth_transport=transport)
    with TestClient(app) as client:
        expect_error(
            client.get("/api/v1/me", headers={"Authorization": f"Bearer {value}"}),
            expected_status,
            code,
        )
    db = postgres_engine(settings.database_url)
    try:
        with db.connect() as connection:
            assert connection.scalar(
                text("SELECT count(*) FROM collectvault.users WHERE id = :id"), {"id": subject}
            ) == 0
    finally:
        db.dispose()
