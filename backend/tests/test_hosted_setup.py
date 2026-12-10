import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt
import psycopg
import pytest
from psycopg import sql
from sqlalchemy.engine import make_url

from scripts import hosted_setup
from scripts.disposable_stack import load_state
from scripts.hosted_setup_target import DEMO_ACCOUNTS, Target

REF = "abcdefghijklmnopqrst"
BACKEND = Path(__file__).resolve().parents[1]


def plan_env(tmp_path):
    return {key: value for key, value in os.environ.items() if not key.startswith(("COLLECTVAULT_", "PG"))} | {
        "COLLECTVAULT_SUPABASE_URL": f"https://{REF}.supabase.co",
        "COLLECTVAULT_DB_ADMIN_URL": f"postgresql://postgres:synthetic@db.{REF}.supabase.co:5432/postgres?sslmode=verify-full",
        "COLLECTVAULT_DB_SSL_ROOT_CERT": str(tmp_path / "test-ca.pem"),
        "COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY": jwt.encode({"role": "service_role", "ref": REF}, "x" * 32),
        "COLLECTVAULT_HOSTED_SETUP_FILE": str(tmp_path / "secrets.json"),
    }


def cli(environment, *args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "scripts.hosted_setup", "--project-ref", REF, *args],
        cwd=BACKEND, env=environment, capture_output=True, text=True, timeout=20,
    )


def test_dry_run_is_offline_and_does_not_write_passwords(tmp_path):
    env = plan_env(tmp_path)
    Path(env["COLLECTVAULT_DB_SSL_ROOT_CERT"]).touch()
    result = cli(env, "--dry-run")
    assert result.returncode == 0, result.stderr
    for part in ("0007_rate_windows", "catalog-demo-v1", "collectvault-listing-photos"):
        assert part in result.stdout
    assert "synthetic" not in result.stdout
    assert not Path(env["COLLECTVAULT_HOSTED_SETUP_FILE"]).exists()


@pytest.mark.parametrize(("setting", "value", "expected"), [
    ("COLLECTVAULT_SUPABASE_URL", "https://different.supabase.co", "HTTPS origin"),
    ("COLLECTVAULT_SUPABASE_URL", f"http://{REF}.supabase.co", "HTTPS origin"),
    ("COLLECTVAULT_SUPABASE_ISSUER", "https://different.supabase.co/auth/v1", "must match"),
    ("COLLECTVAULT_DB_ADMIN_URL", "postgresql://postgres:x@db.wrong.supabase.co:5432/postgres?sslmode=verify-full",
     "named Supabase project"),
    ("COLLECTVAULT_DB_ADMIN_URL",
     "postgresql://postgres.wrong:x@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=verify-full",
     "named Supabase project"),
    ("COLLECTVAULT_DB_ADMIN_URL", f"postgresql://postgres:x@db.{REF}.supabase.co:5432/postgres?sslmode=require",
     "sslmode=verify-full"),
    ("COLLECTVAULT_DB_ADMIN_URL", f"postgresql://postgres:x@db.{REF}.supabase.co:5432/postgres?sslmode=verify-full&hostaddr=127.0.0.1",
     "no connection overrides"),
    ("COLLECTVAULT_DB_ADMIN_URL",
     f"postgresql://postgres.{REF}:x@aws-0-us-east-1.pooler.supabase.com:6543/postgres?sslmode=verify-full",
     "use port 5432"),
    ("COLLECTVAULT_DATABASE_URL", "postgresql://collectvault_api:x@db.wrong.supabase.co:5432/postgres?sslmode=verify-full",
     "named Supabase project"),
    ("COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY", "opaque-key", "legacy service-role JWT"),
    ("COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY",
     jwt.encode({"role": "service_role", "ref": "wrong"}, "x" * 32), "must match"),
    ("COLLECTVAULT_DB_SSL_ROOT_CERT", "relative-ca.pem", "by absolute path"),
    ("COLLECTVAULT_HOSTED_SETUP_FILE", str(BACKEND / "secrets.json"), "outside the repository"),
    ("PGHOSTADDR", "127.0.0.1", "libpq override"),
])
def test_setup_refuses_unbound_or_unverified_settings_before_contacting_any_service(tmp_path, setting, value, expected):
    env = plan_env(tmp_path)
    Path(env["COLLECTVAULT_DB_SSL_ROOT_CERT"]).touch()
    env[setting] = value
    result = cli(env, "--dry-run")
    assert result.returncode == 1 and expected in result.stderr
    assert result.stdout == "" and "synthetic" not in result.stderr
    assert not (tmp_path / "secrets.json").exists()


def test_session_pooler_plan_uses_role_suffix(tmp_path, monkeypatch):
    env = plan_env(tmp_path)
    Path(env["COLLECTVAULT_DB_SSL_ROOT_CERT"]).touch()
    env["COLLECTVAULT_DB_ADMIN_URL"] = (
        f"postgresql://postgres.{REF}:x@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=verify-full"
    )
    for key, value in env.items():
        if key.startswith("COLLECTVAULT_"):
            monkeypatch.setenv(key, value)
    for key in ("COLLECTVAULT_DATABASE_URL", "COLLECTVAULT_MIGRATION_DATABASE_URL", "COLLECTVAULT_SUPABASE_ISSUER"):
        monkeypatch.delenv(key, raising=False)
    target = Target.from_env(REF)
    url = target.role_url("collectvault_api", {"role_passwords": {"collectvault_api": "synthetic"}})
    assert url.username == f"collectvault_api.{REF}"
    assert url.query["sslmode"] == "verify-full" and url.query["gssencmode"] == "disable"


@pytest.mark.skipif(
    not os.environ.get("COLLECTVAULT_TEST_HOSTED_SETUP_STATE_DIR") and os.environ.get("COLLECTVAULT_TEST_HOSTED_SETUP") != "1",
    reason="requires a fresh separate disposable Supabase stack, before running Alembic",
)
def test_setup_with_disposable_postgres_and_auth(tmp_path, monkeypatch, capsys, request):
    state_dir = os.environ.get("COLLECTVAULT_TEST_HOSTED_SETUP_STATE_DIR")
    environment = load_state(state_dir)[2] if state_dir else os.environ
    database = make_url(environment["COLLECTVAULT_TEST_DB_ADMIN_URL"])
    origin = environment["COLLECTVAULT_TEST_AUTH_URL"]
    gateway = urlsplit(origin)
    assert database.host == gateway.hostname == "127.0.0.1"
    assert database.username == "supabase_admin" and database.port not in (None, 54322)
    assert gateway.scheme == "http" and gateway.port not in (None, 54321)
    admin_url = database.render_as_string(hide_password=False)
    private_file = tmp_path / "demo.json"
    request.addfinalizer(lambda: private_file.unlink(missing_ok=True))
    key = environment["COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY"]
    target = Target(REF, origin, database.set(username="postgres"), key, private_file)

    with psycopg.connect(admin_url, autocommit=True) as connection:
        assert connection.execute("SELECT to_regclass('collectvault.alembic_version')").fetchone() == (None,)
        assert connection.execute("SELECT count(*) FROM auth.users").fetchone() == (0,)
        connection.execute("DROP SCHEMA collectvault")
        for role in hosted_setup.ROLES:
            connection.execute(sql.SQL("REVOKE CONNECT ON DATABASE postgres FROM {}").format(sql.Identifier(role)))
            connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

    requests = []
    mock_objects = {}
    lose_photo_reply = True
    actual_client = httpx.Client
    with actual_client(trust_env=False) as upstream:
        signup = upstream.post(f"{origin}/auth/v1/signup", headers={"apikey": key},
                               json={"email": "signup-guard@example.com", "password": "synthetic-test-only-password"})
        assert signup.status_code == 422 and signup.json()["error_code"] == "signup_disabled"
        response = upstream.delete(f"{origin}/storage/v1/bucket/{hosted_setup.BUCKET}", headers={
            "apikey": key, "Authorization": f"Bearer {key}",
        })
        assert response.is_success

        def provider(request):
            nonlocal lose_photo_reply
            assert request.url.host == "127.0.0.1" and request.url.port == gateway.port
            path = request.url.path
            requests.append((request.method, path))
            if path.startswith("/storage/v1/object/"):
                prefix = f"/storage/v1/object/{hosted_setup.BUCKET}/"
                if request.method == "POST" and path.startswith(prefix):
                    object_key = path.removeprefix(prefix)
                    assert object_key not in mock_objects and request.headers["x-upsert"] == "false"
                    assert request.content.startswith(b"\xff\xd8")
                    mock_objects[object_key] = request.content
                    if lose_photo_reply:
                        lose_photo_reply = False
                        raise httpx.ReadError("synthetic failure after storing the photo")
                    return httpx.Response(200)
                prefix = f"/storage/v1/object/authenticated/{hosted_setup.BUCKET}/"
                assert request.method == "GET" and path.startswith(prefix)
                object_key = path.removeprefix(prefix)
                if object_key in mock_objects:
                    return httpx.Response(200, content=mock_objects[object_key])
                return httpx.Response(404)
            return upstream.request(request.method, request.url, headers=request.headers, content=request.content)

        monkeypatch.setattr(Target, "from_env", classmethod(lambda cls, selected: target))
        monkeypatch.setattr(httpx, "Client", lambda **kwargs: actual_client(
            transport=httpx.MockTransport(provider), **kwargs,
        ))

        def execute(*args):
            code = hosted_setup.main(["--project-ref", REF, *args])
            captured = capsys.readouterr()
            return code, json.loads(captured.out) if captured.out else captured.err

        code, status = execute("--status")
        assert code == 0 and status["mode"] == "status" and status["roles"] == []
        assert not private_file.exists()
        assert all(method == "GET" for method, _ in requests)

        with psycopg.connect(admin_url, autocommit=True) as connection:
            connection.execute("CREATE TABLE public.guard_example (value text)")
            connection.execute("INSERT INTO public.guard_example VALUES ('unrelated synthetic row')")
            for args in ((), ("--status",)):
                code, error = execute(*args)
                assert code == 1 and "outside the demo schema" in error
            assert not private_file.exists() and all(method == "GET" for method, _ in requests)
            connection.execute("DROP TABLE public.guard_example")

        code, error = execute()
        assert code == 1 and "Hosted setup failed" in error
        assert len(mock_objects) == 1 and private_file.exists()
        code, interrupted = execute("--status")
        assert code == 0 and interrupted["confirmed_accounts"] == sorted(DEMO_ACCOUNTS)
        assert interrupted["listings"] == 0 and interrupted["verified_objects"] == 1
        code, applied = execute()
        assert code == 0, applied
        assert applied["catalogue_complete"] and applied["bucket_private"]
        assert applied["revision"] == "0007_rate_windows"
        assert applied["confirmed_accounts"] == sorted(DEMO_ACCOUNTS)
        assert applied["verified_objects"] == applied["listings"] == applied["photos"] == len(mock_objects) == 6
        assert stat.S_IMODE(private_file.stat().st_mode) == 0o600
        assert requests.count(("POST", "/auth/v1/admin/users")) == 3
        assert requests.count(("POST", "/storage/v1/bucket")) == 1
        initial_private = private_file.stat().st_mtime_ns, hashlib.sha256(private_file.read_bytes()).digest()

        def rows_snapshot():
            statements = [
                "SELECT md5(string_agg(t::text, ',' ORDER BY t.id)) FROM collectvault.listings t",
                "SELECT md5(string_agg(t::text, ',' ORDER BY t.listing_id)) FROM collectvault.listing_images t",
                "SELECT md5(string_agg(t::text, ',' ORDER BY t.id)) FROM collectvault.users t",
                "SELECT md5(string_agg(t::text, ',' ORDER BY t.id)) FROM collectvault.price_points t",
            ]
            with psycopg.connect(admin_url) as connection:
                assert connection.execute("SELECT count(*) FROM storage.objects").fetchone() == (0,)
                return [connection.execute(statement).fetchone()[0] for statement in statements]

        initial_rows = rows_snapshot()
        requests.clear()
        code, again = execute("--status")
        assert code == 0 and again == applied | {"mode": "status"}
        assert execute() == (0, applied)
        assert rows_snapshot() == initial_rows
        assert (private_file.stat().st_mtime_ns, hashlib.sha256(private_file.read_bytes()).digest()) == initial_private
        assert all(method == "GET" for method, _ in requests)

        passwords = json.loads(private_file.read_text())["account_passwords"]
        for role, (email, _) in DEMO_ACCOUNTS.items():
            session = upstream.post(f"{origin}/auth/v1/token?grant_type=password", headers={
                "apikey": environment["COLLECTVAULT_SUPABASE_PUBLIC_KEY"],
            }, json={"email": email, "password": passwords[role]})
            assert session.status_code == 200 and session.json()["user"]["email_confirmed_at"]

        private_file.chmod(0o644)
        code, error = execute("--status")
        assert code == 1 and "mode 600" in error
        private_file.chmod(0o600)

        with psycopg.connect(admin_url, autocommit=True) as connection:
            connection.execute("UPDATE collectvault.listings SET price_minor = price_minor + 1")
        code, error = execute()
        assert code == 1 and "non-seed listings" in error
        assert all(method == "GET" for method, _ in requests)
