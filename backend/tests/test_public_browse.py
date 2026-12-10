from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.main import create_app

EDGE_KEY = "synthetic-browse-edge-key-for-these-tests"
LISTINGS = "/api/v1/listings"
CATALOGUE = "/api/v1/catalog/sets"


class DatabaseProbe:
    """Counts attempts to open a database connection, without a database service."""

    def __init__(self):
        self.attempts = 0
        self.ready = False

    @contextmanager
    def connect(self):
        self.attempts += 1
        if not self.ready:
            raise OperationalError("synthetic probe", {}, Exception())
        yield self

    begin = connect

    def execute(self, _statement):
        return None


@pytest.fixture
def local():
    return Settings(
        "postgresql://127.0.0.1:1/postgres", "https://auth.example.test",
        "https://auth.example.test/auth/v1", "synthetic-public-key", web_origin="https://web.example.test",
    )


@pytest.fixture
def hosted(local, monkeypatch):
    monkeypatch.setenv("COLLECTVAULT_CURSOR_SECRET", "synthetic-shared-cursor-secret-for-these-tests")
    return replace(local, hosted_sandbox=True)


@contextmanager
def client_with_probe(settings, **kwargs):
    app = create_app(settings, **kwargs)
    with TestClient(app, client=("192.0.2.200", 50000)) as client:
        probe = DatabaseProbe()
        app.state.database = probe
        yield client, probe


def edge_headers(ip, key=EDGE_KEY):
    return {"X-CollectVault-Browse-Key": key, "X-CollectVault-Client-IP": ip}


def test_direct_admission_limits_catalogue_and_marketplace_before_connecting(hosted):
    with client_with_probe(hosted) as (client, database):
        for i in range(60):
            response = client.get(CATALOGUE, headers={
                "Origin": "https://web.example.test", "X-Real-IP": f"192.0.2.{i + 1}",
                "X-Forwarded-For": f"198.51.100.{i + 1}",
            })
            assert response.status_code == 503
        assert database.attempts == 60
        for path in (CATALOGUE, f"/api/v1/catalog/variants/{uuid4()}/prices?condition=NM",
                     LISTINGS, f"{LISTINGS}/{uuid4()}"):
            response = client.get(path, headers={"Origin": "https://web.example.test", **edge_headers("192.0.2.100")})
            assert response.status_code == 429
            assert response.json()["error"]["code"] == "RATE_LIMITED"
            assert response.headers["access-control-allow-origin"] == "https://web.example.test"
            assert response.headers["cache-control"] == "no-store"
            assert 1 <= int(response.headers["retry-after"]) <= 60
        assert database.attempts == 60
        database.ready = True
        for _ in range(3):
            assert client.get("/health/ready").status_code == 200
        assert database.attempts == 61


def test_authenticated_edge_isolates_visitors_and_rejects_untrusted_identity(hosted):
    settings = replace(hosted, browse_edge_secret=EDGE_KEY)
    with client_with_probe(settings) as (client, database):
        for _ in range(60):
            assert client.get(CATALOGUE).status_code == 503
        invalid = (
            edge_headers("192.0.2.1", key="wrong-secret"),
            {"X-CollectVault-Browse-Key": EDGE_KEY, "X-Vercel-Forwarded-For": "192.0.2.1"},
            edge_headers("192.0.2.1, 192.0.2.2"),
            [*edge_headers("192.0.2.1").items(), ("X-CollectVault-Client-IP", "192.0.2.2")],
            [*edge_headers("192.0.2.1").items(), ("X-CollectVault-Browse-Key", EDGE_KEY)],
        )
        for headers in invalid:
            assert client.get(CATALOGUE, headers=headers).status_code == 429
        assert database.attempts == 60

        for _ in range(45):
            assert client.get(CATALOGUE, headers=edge_headers("192.0.2.1")).status_code == 503
        assert client.get(LISTINGS, headers=edge_headers("::ffff:192.0.2.1")).status_code == 429
        assert client.get(LISTINGS, headers=edge_headers("192.0.2.2")).status_code == 503

        for _ in range(45):
            assert client.get(LISTINGS, headers=edge_headers("2001:db8:1:2::1")).status_code == 503
        assert client.get(CATALOGUE, headers=edge_headers("2001:0db8:0001:0002::abcd")).status_code == 429
        assert client.get(CATALOGUE, headers=edge_headers("2001:db8:1:3::1")).status_code == 503
        assert client.get("/api/v1/seller/listings", headers=edge_headers("192.0.2.2")).status_code == 401
        assert database.attempts == 152


def test_web_ceiling_limits_distinct_visitors_and_the_window_resets(hosted):
    clock = [25.0]
    settings = replace(hosted, browse_edge_secret=EDGE_KEY)
    with client_with_probe(settings, public_clock=lambda: clock[0]) as (client, database):
        for i in range(300):
            assert client.get(CATALOGUE, headers=edge_headers(f"2001:db8:{i:x}::1")).status_code == 503
        denied = client.get(CATALOGUE, headers=edge_headers("2001:db8:400::1"))
        assert denied.status_code == 429 and denied.headers["retry-after"] == "60"
        assert database.attempts == 300
        assert client.get(CATALOGUE).status_code == 503  # The web limit does not spend the direct budget.
        clock[0] += 60
        assert client.get(CATALOGUE, headers=edge_headers("2001:db8:400::1")).status_code == 503
        assert database.attempts == 302


def test_readiness_shares_successes_and_failures_across_pollers(hosted):
    time = [5.0]
    with client_with_probe(hosted, public_clock=lambda: time[0]) as (client, database):
        assert client.get("/health/live").status_code == 200 and database.attempts == 0
        with ThreadPoolExecutor(max_workers=6) as callers:
            responses = list(callers.map(lambda _: client.get("/health/ready"), range(12)))
        assert [response.status_code for response in responses] == [503] * 12
        assert database.attempts == 1
        database.ready = True
        time[0] += 4.9
        assert client.get("/health/ready").status_code == 503 and database.attempts == 1
        time[0] += 0.2
        assert client.get("/health/ready").status_code == 200 and database.attempts == 2
        database.ready = False
        assert client.get("/health/ready").status_code == 200 and database.attempts == 2
        time[0] += 5
        assert client.get("/health/ready").status_code == 503 and database.attempts == 3


def test_ready_pollers_return_while_the_database_probe_is_in_progress(hosted, monkeypatch):
    entered, release = Event(), Event()
    with client_with_probe(hosted) as (client, database):
        original_connect = database.connect

        @contextmanager
        def slow_connect():
            entered.set()
            assert release.wait(5)
            with original_connect() as connection:
                yield connection

        monkeypatch.setattr(database, "connect", slow_connect)
        with ThreadPoolExecutor(max_workers=2) as callers:
            first = callers.submit(client.get, "/health/ready")
            try:
                assert entered.wait(2)
                second = callers.submit(client.get, "/health/ready")
                assert second.result(timeout=2).status_code == 503
                assert database.attempts == 0
            finally:
                release.set()
            assert first.result(timeout=2).status_code == 503
        assert database.attempts == 1


def test_local_catalogue_and_readiness_keep_existing_behavior(local):
    with client_with_probe(local) as (client, database):
        for _ in range(62):
            assert client.get(CATALOGUE).status_code == 503
        assert database.attempts == 62
        assert client.get("/health/ready").status_code == 503
        database.ready = True
        assert client.get("/health/ready").status_code == 200
        assert database.attempts == 64


def test_malformed_edge_secret_is_refused_without_echoing_it(hosted):
    weak = "synthetic-too-short"
    assert weak not in repr(replace(hosted, browse_edge_secret=weak))
    with pytest.raises(ValueError, match="COLLECTVAULT_BROWSE_EDGE_SECRET") as failed:
        with TestClient(create_app(replace(hosted, browse_edge_secret=weak))):
            pass
    assert weak not in str(failed.value)
