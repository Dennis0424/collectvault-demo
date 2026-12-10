"""Phase 4 migration on scratch databases in the disposable PostgreSQL cluster.

Covers empty to 0005_checkout, a populated Phase 3 database upgraded with unchanged rows in all ten earlier
tables, and downgrade then re-upgrade. Needs the disposable stack's administrator URL to create and drop databases.
Since Phase 5 adds 0006_account_names, these tests target 0005_checkout by name instead of the moving head;
tests/test_phase5_migration.py covers 0005 to the new head.
"""

import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_PHASE4") != "1" or not os.environ.get("COLLECTVAULT_TEST_DB_ADMIN_URL"),
    reason="requires the disposable stack's PostgreSQL administrator URL",
)
BACKEND = Path(__file__).resolve().parents[1]
EARLIER_TABLES = (
    "users", "card_sets", "catalog_items", "item_variants", "price_points", "vault_items",
    "listings", "listing_images", "audit_events", "listing_upload_discards",
)
CHECKOUT_TABLES = ("orders", "reservations", "payment_attempts", "idempotency_keys", "stripe_events", "checkout_jobs")
PHASE3_HEAD, HEAD = "0004_upload_discards", "0005_checkout"


def with_database(url: str, name: str, *, libpq: bool = False) -> str:
    parsed = make_url(url).set(database=name)
    if libpq:
        parsed = parsed.set(drivername="postgresql")
    return parsed.render_as_string(hide_password=False)


@contextmanager
def scratch_database():
    name = f"cv_phase4_{uuid4().hex[:12]}"
    admin = os.environ["COLLECTVAULT_TEST_DB_ADMIN_URL"]
    with psycopg.connect(with_database(admin, "postgres", libpq=True), autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO collectvault_migrator, collectvault_api").format(
            sql.Identifier(name)))
    try:
        with psycopg.connect(with_database(admin, name, libpq=True), autocommit=True) as connection:
            connection.execute("CREATE SCHEMA collectvault AUTHORIZATION collectvault_migrator")
        yield with_database(os.environ["COLLECTVAULT_MIGRATION_DATABASE_URL"], name)
    finally:
        with psycopg.connect(with_database(admin, "postgres", libpq=True), autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def alembic(url: str, *args: str):
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=BACKEND, capture_output=True, text=True, timeout=180,
        env=os.environ | {"COLLECTVAULT_MIGRATION_DATABASE_URL": url},
    )
    assert result.returncode == 0, f"alembic {' '.join(args)} failed: {result.stderr[-1500:]}"


def connect(url: str):
    return psycopg.connect(make_url(url).set(drivername="postgresql").render_as_string(hide_password=False))


def revision(url: str) -> str:
    with connect(url) as connection:
        return connection.execute("SELECT version_num FROM collectvault.alembic_version").fetchone()[0]


def tables(url: str) -> set[str]:
    with connect(url) as connection:
        rows = connection.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'collectvault'").fetchall()
    return {row[0] for row in rows} - {"alembic_version"}


def table_hashes(url: str) -> dict:
    hashes = {}
    with connect(url) as connection:
        for table in EARLIER_TABLES:
            hashes[table] = connection.execute(sql.SQL(
                "SELECT count(*), md5(coalesce(string_agg(r::text, E'\\n' ORDER BY r::text), '')) FROM {} r"
            ).format(sql.Identifier("collectvault", table))).fetchone()
    return hashes


def populate_phase3(url: str):
    ids = {name: uuid4() for name in (
        "seller", "buyer", "moderator", "set", "item", "variant", "price", "vault", "active", "sold", "hidden",
        "photo", "discard", "audit",
    )}
    with connect(url) as connection:
        for statement in (
            "INSERT INTO collectvault.users (id, display_name, is_moderator) VALUES "
            "(%(seller)s, 'Fixture seller', false), (%(buyer)s, 'Fixture buyer', false), "
            "(%(moderator)s, 'Fixture moderator', true)",
            "INSERT INTO collectvault.card_sets (id, source_key, name, released_on) "
            "VALUES (%(set)s, 'fixture-set', 'Fixture Set', '2024-01-01')",
            "INSERT INTO collectvault.catalog_items (id, set_id, collector_number, name) "
            "VALUES (%(item)s, %(set)s, '001', 'Fixture Card')",
            "INSERT INTO collectvault.item_variants (id, catalog_item_id, language, finish, rarity) "
            "VALUES (%(variant)s, %(item)s, 'en', 'holo', 'Rare')",
            "INSERT INTO collectvault.price_points (id, variant_id, condition, currency, source, amount_minor, observed_on) "
            "VALUES (%(price)s, %(variant)s, 'NM', 'MYR', 'demo_seed', 1500, '2026-11-01')",
            "INSERT INTO collectvault.vault_items (id, owner_id, variant_id, condition, acquisition_cost_minor, note) "
            "VALUES (%(vault)s, %(buyer)s, %(variant)s, 'NM', 1200, 'Synthetic note')",
            "INSERT INTO collectvault.listings (id, seller_id, variant_id, condition, price_minor, description, status, "
            "version) VALUES (%(active)s, %(seller)s, %(variant)s, 'NM', 1500, 'Fixture', 'active', 3), "
            "(%(sold)s, %(seller)s, %(variant)s, 'LP', 900, NULL, 'sold', 4), "
            "(%(hidden)s, %(seller)s, %(variant)s, 'MP', 700, 'Hidden fixture', 'moderated', 2)",
            "INSERT INTO collectvault.listing_images (listing_id, client_upload_id, object_key, upload_sha256, "
            "object_sha256, status, position) VALUES (%(active)s, %(photo)s, 'listings/fixture/photo.jpg', "
            "repeat('a', 64), repeat('b', 64), 'ready', 1)",
            "INSERT INTO collectvault.listing_upload_discards (listing_id, client_upload_id) VALUES (%(active)s, %(discard)s)",
            "INSERT INTO collectvault.audit_events (id, actor_id, action, target_type, target_id, details) "
            "VALUES (%(audit)s, %(moderator)s, 'listing_hidden', 'listing', %(hidden)s, '{\"reason\": \"fixture\"}')",
        ):
            connection.execute(statement, ids)


def test_empty_database_upgrades_to_head_downgrades_and_upgrades_again():
    with scratch_database() as url:
        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD
        assert set(CHECKOUT_TABLES) <= tables(url)
        with connect(url) as connection:
            triggers = {row[0] for row in connection.execute(
                "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgrelid::regclass::text LIKE 'collectvault.%'"
            )}
            assert triggers == {f"{table}_transition_guard" for table in ("orders", "reservations", "payment_attempts")}
            for table in CHECKOUT_TABLES:
                assert connection.execute(
                    "SELECT has_table_privilege('collectvault_api', %s, 'SELECT')", (f"collectvault.{table}",),
                ).fetchone()[0]
                assert not connection.execute(
                    "SELECT has_table_privilege('collectvault_api', %s, 'DELETE')", (f"collectvault.{table}",),
                ).fetchone()[0]

        alembic(url, "downgrade", PHASE3_HEAD)
        assert revision(url) == PHASE3_HEAD
        assert not set(CHECKOUT_TABLES) & tables(url)
        with connect(url) as connection:
            assert connection.execute(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'collectvault' AND p.proname LIKE 'guard_%'"
            ).fetchone()[0] == 0
        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD


def test_populated_phase3_database_keeps_every_earlier_row():
    with scratch_database() as url:
        alembic(url, "upgrade", PHASE3_HEAD)
        populate_phase3(url)
        before = table_hashes(url)
        assert all(count >= 1 for count, _ in before.values())

        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD and table_hashes(url) == before
        alembic(url, "downgrade", PHASE3_HEAD)
        assert table_hashes(url) == before
        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD and table_hashes(url) == before
