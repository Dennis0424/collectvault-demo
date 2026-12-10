"""Real local PostgreSQL, FastAPI and Supabase acceptance for Phase 2."""

import json
import os
import subprocess
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from app.config import Settings
from app.db import postgres_engine
from scripts.import_catalog import DEFAULT_FIXTURE, CatalogueFixture, import_fixture
from test_auth import expect_error
from test_local import API_URL, verified_member


pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_LOCAL") != "1",
    reason="requires the disposable running local Supabase and FastAPI stack",
)


@pytest.fixture
def http():
    with httpx.Client(base_url=f"{API_URL}/api/v1", timeout=5, trust_env=False) as client:
        yield client


@pytest.fixture
def migrator():
    engine = postgres_engine(os.environ["COLLECTVAULT_MIGRATION_DATABASE_URL"])
    try:
        yield engine
    finally:
        engine.dispose()


def test_atomic_import_and_stable_ids(migrator):
    def snapshot():
        tables = ("card_sets", "catalog_items", "item_variants", "price_points")
        with migrator.connect() as connection:
            return tuple(
                connection.execute(text(f"SELECT id, updated_at FROM collectvault.{table} ORDER BY id")).all()
                for table in tables
            )

    before = snapshot()
    for options in (["--dry-run"], [], []):
        result = subprocess.check_output(
            ["python", "-m", "scripts.import_catalog", *options], text=True
        )
        report = json.loads(result)
        assert report["version"] == "catalog-demo-v1"
        assert report["dry_run"] == bool(options)
        assert {
            table: counts["unchanged"] for table, counts in report["tables"].items()
        } == {"card_sets": 2, "catalog_items": 5, "item_variants": 6, "price_points": 15}
        assert snapshot() == before

    fixture = CatalogueFixture.model_validate_json(DEFAULT_FIXTURE.read_bytes())
    synthetic_set = fixture.sets[0].model_copy(update={"source_key": f"test_{uuid4().hex}"})
    plan = fixture.model_copy(update={"sets": [synthetic_set]})
    assert import_fixture(migrator, plan, dry_run=True)["tables"]["card_sets"]["inserted"] == 1
    assert snapshot() == before
    invalid_update = fixture.model_copy(update={"sets": [synthetic_set, synthetic_set]})
    with pytest.raises(ValueError, match="Duplicate stable key"):
        import_fixture(migrator, invalid_update, dry_run=False)
    assert snapshot() == before


def test_public_catalogue_search_pagination_and_price_series(http):
    sets = http.get("catalog/sets", params={"limit": 1}).json()
    base = sets["items"][0]
    assert base["name"] == "Base Set"
    rest = http.get("catalog/sets", params={"limit": 1, "cursor": sets["next_cursor"]}).json()
    modern = rest["items"][0]
    assert modern["name"] == "Scarlet & Violet—151"
    assert rest["next_cursor"] is None

    all_pikachu = http.get("catalog/variants", params={"q": "  pIkAcHu  "}).json()["items"]
    assert len(all_pikachu) == 3
    assert [(row["card_name"].lower(), row["id"]) for row in all_pikachu] == sorted(
        (row["card_name"].lower(), row["id"]) for row in all_pikachu
    )
    first = http.get("catalog/variants", params={"q": "pikachu", "limit": 1}).json()
    second = http.get("catalog/variants", params={"q": "pikachu", "cursor": first["next_cursor"]}).json()
    assert first["items"] + second["items"] == all_pikachu
    for params in (
        {"q": "charizard", "cursor": first["next_cursor"]},
        {"cursor": first["next_cursor"] + "0"},
    ):
        invalid = http.get("catalog/variants", params=params)
        assert invalid.status_code == 400
        assert invalid.json()["error"]["code"] == "INVALID_CURSOR"

    number = http.get("catalog/variants", params={"q": "025", "set_id": modern["id"]}).json()["items"]
    assert {row["finish"] for row in number} == {"normal", "reverse_holo"}
    assert all(row["image_url"] is None and row["collector_number"] == "025" for row in number)
    assert http.get("catalog/variants", params={"q": "025", "set_id": base["id"]}).json()["items"] == []
    assert http.get("catalog/variants", params={"q": "violet"}).json()["items"]
    assert http.get("catalog/variants", params={"q": "Charizard Pikachu"}).json()["items"] == []
    assert http.get("catalog/variants", params={"limit": 0}).status_code == 422
    assert http.get("catalog/variants", params={"unexpected": "1"}).status_code == 422
    assert http.get("catalog/variants", params={"set_id": "bad"}).status_code == 422

    normal = next(row for row in number if row["finish"] == "normal")
    detail = http.get(f'catalog/variants/{normal["id"]}')
    assert detail.status_code == 200
    assert detail.json() == normal
    assert detail.headers["x-request-id"]
    price_path = f'catalog/variants/{normal["id"]}/prices'
    series = http.get(price_path, params={"condition": "NM", "from": "2026-10-22", "to": "2026-11-27"})
    assert series.status_code == 200
    assert series.json() == {
        "variant_id": normal["id"], "condition": "NM", "currency": "MYR",
        "points": [
            {"amount_minor": 400, "observed_on": "2026-10-22", "source": "demo_seed"},
            {"amount_minor": 500, "observed_on": "2026-11-14", "source": "demo_seed"},
            {"amount_minor": 600, "observed_on": "2026-11-27", "source": "demo_seed"},
        ],
    }
    assert http.get(price_path, params={"condition": "HP"}).json()["points"] == []
    assert http.get(price_path, params={"condition": "NM", "from": "2026-01-01", "to": "2027-01-01"}).status_code == 200
    for params in (
        {"condition": "NM", "from": "2026-10-22"},
        {"condition": "NM", "from": "2027-01-01", "to": "2026-01-01"},
        {"condition": "NM", "from": "2026-01-01", "to": "2027-01-02"},
        {"condition": "NM", "from": "20261123", "to": "2026-11-28"},
        {"condition": "XX"},
        {"condition": "NM", "unexpected": "1"},
        {},
    ):
        invalid = http.get(price_path, params=params)
        assert invalid.status_code == 422
        issue = invalid.json()["error"]
        assert issue["code"] == "VALIDATION_FAILED" and issue["details"]["fields"]
    assert http.get(f"catalog/variants/{uuid4()}").status_code == 404


@pytest.fixture
def pricing_variants(migrator):
    set_id, card_id = uuid4(), uuid4()
    variants = {name: uuid4() for name in ("boundary", "stale", "future", "other_condition", "unrelated", "missing")}
    with migrator.begin() as connection:
        today = connection.scalar(text("SELECT timezone('UTC', now())::date"))
        connection.execute(
            text("INSERT INTO collectvault.card_sets (id, source_key, name) VALUES (:id, :source, 'Test set')"),
            {"id": set_id, "source": f"test_{set_id.hex}"},
        )
        connection.execute(
            text("INSERT INTO collectvault.catalog_items (id, set_id, collector_number, name) "
                 "VALUES (:id, :set, '1', 'Pricing test card')"),
            {"id": card_id, "set": set_id},
        )
        connection.execute(
            text("INSERT INTO collectvault.item_variants (id, catalog_item_id, language, finish) "
                 "VALUES (:id, :card, 'en', :finish)"),
            [{"id": variant_id, "card": card_id, "finish": name} for name, variant_id in variants.items()],
        )
        observations = (
            ("boundary", "NM", 30, 1200), ("boundary", "NM", 31, 3100), ("boundary", "NM", -1, 9500),
            ("stale", "NM", 31, 3000), ("future", "NM", -1, 8500),
            ("other_condition", "LP", 5, 1600), ("unrelated", "NM", 1, 2700),
        )
        connection.execute(
            text("INSERT INTO collectvault.price_points "
                 "(id, variant_id, condition, currency, source, observed_on, amount_minor) "
                 "VALUES (:id, :variant, :condition, 'MYR', 'demo_seed', :date, :amount)"),
            [
                {
                    "id": uuid4(), "variant": variants[name], "condition": condition,
                    "date": today - timedelta(days=age), "amount": amount,
                }
                for name, condition, age, amount in observations
            ],
        )
    try:
        yield {name: str(variant_id) for name, variant_id in variants.items()}, today
    finally:
        with migrator.begin() as connection:
            for table in ("vault_items", "price_points"):
                connection.execute(
                    text(f"DELETE FROM collectvault.{table} WHERE variant_id = ANY(:ids)"),
                    {"ids": list(variants.values())},
                )
            connection.execute(text("DELETE FROM collectvault.item_variants WHERE catalog_item_id = :id"), {"id": card_id})
            connection.execute(text("DELETE FROM collectvault.catalog_items WHERE id = :id"), {"id": card_id})
            connection.execute(text("DELETE FROM collectvault.card_sets WHERE id = :id"), {"id": set_id})


def test_private_vault_copies_price_freshness_and_two_users(http, pricing_variants):
    variants, today = pricing_variants
    path = f'catalog/variants/{variants["boundary"]}/prices'
    daily = http.get(path, params={"condition": "NM"}).json()["points"]
    assert [point["amount_minor"] for point in daily] == [3100, 1200]
    assert daily[-1]["observed_on"] == (today - timedelta(days=30)).isoformat()

    expect_error(http.get("vault/items"), 401, "UNAUTHENTICATED")
    settings = Settings.from_env()
    _, token_a = verified_member(http, settings.supabase_public_key)
    _, token_b = verified_member(http, settings.supabase_public_key)
    a = {"Authorization": f"Bearer {token_a}", "Origin": settings.web_origin}
    b = {"Authorization": f"Bearer {token_b}", "Origin": settings.web_origin}

    def add(headers, variant, **extra):
        result = http.post("vault/items", headers=headers, json={"variant_id": variants[variant], "condition": "NM"} | extra)
        assert result.status_code == 201
        assert result.headers["cache-control"] == "no-store"
        return result.json()

    def summary(headers, total, priced, value, known, cost):
        result = http.get("vault/summary", headers=headers)
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        body = result.json()
        assert body.pop("as_of").endswith("Z")
        assert body == {
            "currency": "MYR", "total_items": total, "priced_items": priced, "unpriced_items": total - priced,
            "estimated_value_minor": value, "known_cost_items": known, "known_cost_minor": cost,
        }

    summary(a, 0, 0, None, 0, None)
    first = add(a, "boundary", acquisition_cost_minor=0, note="  Copy A  ")
    duplicate = add(a, "boundary")
    assert first["id"] != duplicate["id"]
    assert first["note"] == "Copy A" and first["acquisition_cost_minor"] == 0
    assert duplicate["acquisition_cost_minor"] is None and duplicate["note"] is None
    for name in ("stale", "future", "other_condition", "missing"):
        add(a, name)
    other = add(b, "unrelated", acquisition_cost_minor=900)
    summary(a, 6, 2, 2400, 1, 0)
    summary(b, 1, 1, 2700, 1, 900)

    page = http.get("vault/items", headers=a, params={"limit": 1}).json()
    rest = http.get("vault/items", headers=a, params={"cursor": page["next_cursor"]}).json()
    rows = page["items"] + rest["items"]
    assert len({item["id"] for item in rows}) == 6
    assert [(item["created_at"], item["id"]) for item in rows] == sorted(
        ((item["created_at"], item["id"]) for item in rows), reverse=True
    )
    expect_error(http.get("vault/items", headers=b, params={"cursor": page["next_cursor"]}), 400, "INVALID_CURSOR")
    assert [item["id"] for item in http.get("vault/items", headers=b).json()["items"]] == [other["id"]]

    route = f'vault/items/{first["id"]}'
    expect_error(http.patch(route, headers=b, json={"note": "another member"}), 404, "NOT_FOUND")
    expect_error(http.delete(route, headers=b), 404, "NOT_FOUND")
    for invalid in ({}, {"condition": None}, {"variant_id": other["variant"]["id"]}, {"acquisition_cost_minor": True}):
        assert http.patch(route, headers=a, json=invalid).status_code == 422

    patch = http.patch(route, headers=a, json={"condition": "LP"})
    assert patch.status_code == 200
    assert patch.json()["note"] == "Copy A" and patch.json()["acquisition_cost_minor"] == 0
    assert patch.json()["variant"] == first["variant"] and patch.json()["created_at"] == first["created_at"]
    summary(a, 6, 1, 1200, 1, 0)
    cleared = http.patch(route, headers=a, json={"note": None, "acquisition_cost_minor": None}).json()
    assert cleared["condition"] == "LP"
    assert cleared["note"] is None and cleared["acquisition_cost_minor"] is None
    summary(a, 6, 1, 1200, 0, None)

    removed = http.delete(f'vault/items/{duplicate["id"]}', headers=a)
    assert removed.status_code == 204 and not removed.content
    assert removed.headers["cache-control"] == "no-store" and removed.headers["x-request-id"]
    summary(a, 5, 0, None, 0, None)
    summary(b, 1, 1, 2700, 1, 900)


def test_phase2_database_grants(migrator):
    with migrator.connect() as connection:
        for table in ("card_sets", "catalog_items", "item_variants", "price_points", "vault_items"):
            params = {"name": f"collectvault.{table}"}
            for role in ("anon", "authenticated"):
                assert not connection.scalar(
                    text("SELECT has_table_privilege(:role, :name, 'SELECT')"), params | {"role": role}
                )
            assert connection.scalar(
                text("SELECT has_table_privilege('collectvault_api', :name, 'SELECT')"), params
            )
            if table != "vault_items":
                assert not connection.scalar(
                    text("SELECT has_any_column_privilege('collectvault_api', :name, 'INSERT, UPDATE')"), params
                )
        for column in ("owner_id", "variant_id"):
            assert not connection.scalar(
                text("SELECT has_column_privilege('collectvault_api', 'collectvault.vault_items', :field, 'UPDATE')"),
                {"field": column},
            )
