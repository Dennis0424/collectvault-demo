"""Run against the project-local API, PostgreSQL, Supabase Auth, and mailbox."""

import os
import re
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import Settings
from app.db import postgres_engine
from test_auth import expect_error


pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_LOCAL") != "1",
    reason="requires the disposable running local Supabase and FastAPI stack",
)
# A disposable stack (scripts/disposable_stack.py) supplies its own loopback endpoints.
API_URL = os.environ.get("COLLECTVAULT_TEST_API_URL", "http://127.0.0.1:8000")
AUTH_URL = os.environ.get("COLLECTVAULT_TEST_AUTH_URL", "http://127.0.0.1:54321")
MAIL_URL = os.environ.get("COLLECTVAULT_TEST_MAIL_URL", "http://127.0.0.1:54324")


def verified_member(http, api_key):
    signup = {"email": f"phase1-{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
    gateway_headers = {"apikey": api_key}
    response = http.post(f"{AUTH_URL}/auth/v1/signup", headers=gateway_headers, json=signup)
    assert response.status_code in {200, 201}, f"Supabase signup returned {response.status_code}"
    subject = response.json()["id"]
    assert response.json().get("email_confirmed_at") is None

    password_grant = f"{AUTH_URL}/auth/v1/token?grant_type=password"
    pending = http.post(password_grant, headers=gateway_headers, json=signup)
    assert pending.status_code == 400
    assert pending.json()["error_code"] == "email_not_confirmed"

    deadline = monotonic() + 15
    while monotonic() < deadline:
        inbox = http.get(f"{MAIL_URL}/api/v1/messages").json()
        for message in inbox["messages"]:
            if any(entry["Address"] == signup["email"] for entry in message["To"]):
                break
        else:
            sleep(0.25)
            continue
        break
    else:
        pytest.fail("No local verification email arrived for the synthetic signup.")

    email = http.get(f'{MAIL_URL}/api/v1/message/{message["ID"]}').json()
    link = re.search(r'href="([^"]+/auth/v1/verify\?[^"]+)"', email["HTML"])
    assert link is not None, "The local email did not contain a confirmation link."
    confirmation_url = unescape(link.group(1))
    assert urlsplit(confirmation_url).netloc == urlsplit(AUTH_URL).netloc
    confirmation = http.get(confirmation_url, follow_redirects=False)
    assert confirmation.status_code in {302, 303}
    if "error=" in confirmation.headers["location"]:
        pytest.fail("The local Auth confirmation returned an error.", pytrace=False)

    session = http.post(password_grant, headers=gateway_headers, json=signup)
    assert session.status_code == 200, f"Verified Supabase sign-in returned {session.status_code}"
    return subject, session.json()["access_token"]


def test_local_verified_sign_in_and_postgres_gates():
    settings = Settings.from_env()
    assert settings.supabase_url == AUTH_URL
    migration_url = os.environ["COLLECTVAULT_MIGRATION_DATABASE_URL"]
    database = postgres_engine(settings.database_url)
    migrator = postgres_engine(migration_url)

    try:
        with httpx.Client(timeout=5, trust_env=False) as http:
            for path in ("/health/live", "/health/ready"):
                health = http.get(f"{API_URL}{path}")
                assert health.status_code == 200
                assert health.json() == {"status": "ok"}
                assert health.headers["x-request-id"]

            subject, token = verified_member(http, settings.supabase_public_key)
            headers = {"Authorization": f"Bearer {token}", "Origin": settings.web_origin}
            with ThreadPoolExecutor(max_workers=4) as pool:
                responses = list(pool.map(lambda _: http.get(f"{API_URL}/api/v1/me", headers=headers), range(4)))

            account = responses[0].json()
            assert account == {
                "id": subject,
                "display_name": f"Collector {subject.replace('-', '')[:12]}",
                "is_moderator": False,
            }
            for result in responses:
                assert result.status_code == 200
                assert result.json() == account
                assert result.headers["cache-control"] == "no-store"
                assert result.headers["x-request-id"]
                assert result.headers["access-control-allow-origin"] == settings.web_origin

            denied_origin = http.options(
                f"{API_URL}/api/v1/me",
                headers={"Origin": "http://127.0.0.1:3001", "Access-Control-Request-Method": "GET"},
            )
            assert "access-control-allow-origin" not in denied_origin.headers

            subprocess.run(["alembic", "upgrade", "head"], check=True)
            repeat = http.get(f"{API_URL}/api/v1/me", headers=headers)
            assert repeat.status_code == 200
            assert repeat.json() == account

            with migrator.connect() as connection:
                migration_scripts = ScriptDirectory.from_config(Config("alembic.ini"))
                expected_head = migration_scripts.get_current_head()
                assert connection.scalar(text("SELECT version_num FROM collectvault.alembic_version")) == expected_head
                assert "0001_accounts" in {
                    revision.revision for revision in migration_scripts.iterate_revisions(expected_head, "base")
                }
                assert connection.scalar(
                    text("SELECT count(*) FROM collectvault.users WHERE id = :id"), {"id": subject}
                ) == 1
                for role in ("anon", "authenticated"):
                    assert not connection.scalar(
                        text("SELECT has_schema_privilege(:role, 'collectvault', 'USAGE')"), {"role": role}
                    )
                    assert not connection.scalar(
                        text("SELECT has_table_privilege(:role, 'collectvault.users', 'SELECT')"), {"role": role}
                    )

            for auth_headers in ({}, {"Authorization": f"Bearer {token}"}):
                data_api = http.get(
                    f"{AUTH_URL}/rest/v1/users",
                    headers={"apikey": settings.supabase_public_key, "Accept-Profile": "collectvault"} | auth_headers,
                )
                assert data_api.status_code == 406
                assert data_api.json()["code"] == "PGRST106"

            with database.connect() as connection:
                transaction = connection.begin()
                try:
                    with pytest.raises(DBAPIError) as denied:
                        connection.execute(text("CREATE TABLE collectvault.phase_one_ddl_probe (id integer)"))
                    assert denied.value.orig.sqlstate == "42501"
                finally:
                    transaction.rollback()

            with migrator.begin() as connection:
                connection.execute(
                    text("UPDATE collectvault.users SET is_moderator = true WHERE id = :id"), {"id": subject}
                )
            reread = http.get(f"{API_URL}/api/v1/me", headers=headers)
            assert reread.status_code == 200
            assert reread.json() == account | {"is_moderator": True}

            with migrator.begin() as connection:
                connection.execute(
                    text("UPDATE collectvault.users SET status = 'disabled' WHERE id = :id"), {"id": subject}
                )
            expect_error(http.get(f"{API_URL}/api/v1/me", headers=headers), 403, "ACCOUNT_DISABLED")
    finally:
        database.dispose()
        migrator.dispose()
