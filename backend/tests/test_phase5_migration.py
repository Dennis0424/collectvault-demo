"""Phase 5 migration 0006_account_names on scratch databases in the disposable PostgreSQL cluster.

Covers empty to head, a populated 0005 database (Phase 3 fixture plus a shipped order) upgraded with every row unchanged, downgrade then re-upgrade,
and what the runtime login may change on an account row afterwards. Needs the disposable stack's administrator
URL to create and drop databases.
"""

import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import errors, sql
from psycopg.types.json import Jsonb
from sqlalchemy.engine import make_url

from test_phase4_migration import (
    CHECKOUT_TABLES, EARLIER_TABLES, alembic, connect, populate_phase3, revision, scratch_database,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("COLLECTVAULT_TEST_PHASE5") != "1" or not os.environ.get("COLLECTVAULT_TEST_DB_ADMIN_URL"),
    reason="requires the disposable stack's PostgreSQL administrator URL",
)
PREVIOUS, HEAD = "0005_checkout", "0006_account_names"
EDITABLE = ("display_name", "updated_at")
FIXED = ("id", "status", "is_moderator", "created_at")


def runtime_url(migration_url: str) -> str:
    """The API login against the same scratch database."""
    name = make_url(migration_url).database
    return make_url(os.environ["COLLECTVAULT_DATABASE_URL"]).set(database=name, drivername="postgresql") \
        .render_as_string(hide_password=False)


def column_rights(url: str) -> dict[str, bool]:
    with connect(url) as connection:
        return {column: connection.execute(
            "SELECT has_column_privilege('collectvault_api', 'collectvault.users', %s, 'UPDATE')", (column,),
        ).fetchone()[0] for column in EDITABLE + FIXED}


def all_rows(url: str) -> dict:
    hashes = {}
    with connect(url) as connection:
        for table in EARLIER_TABLES + CHECKOUT_TABLES:
            hashes[table] = connection.execute(sql.SQL(
                "SELECT count(*), md5(coalesce(string_agg(r::text, E'\\n' ORDER BY r::text), '')) FROM {} r"
            ).format(sql.Identifier("collectvault", table))).fetchone()
    return hashes


def populate_checkout(url: str):
    """A confirmed, shipped synthetic order with its consumed hold, on the Phase 3 fixture's sold listing."""
    with connect(url) as connection:
        seller, buyer, listing_id, variant = connection.execute(
            "SELECT (SELECT id FROM collectvault.users WHERE display_name = 'Fixture seller'), "
            "(SELECT id FROM collectvault.users WHERE display_name = 'Fixture buyer'), "
            "(SELECT id FROM collectvault.listings WHERE status = 'sold'), "
            "(SELECT id FROM collectvault.item_variants LIMIT 1)"
        ).fetchone()
        order_id = uuid4()
        snapshot = {"variant_id": str(variant), "set_name": "Fixture Set", "card_name": "Fixture Card",
                    "collector_number": "001", "language": "en", "finish": "holo", "condition": "LP"}
        address = {"recipient_name": "Fixture recipient", "line1": "Fixture line", "line2": None,
                   "city": "Fixture City", "state": "Selangor", "postal_code": "40000", "country": "MY"}
        connection.execute(
            "INSERT INTO collectvault.orders (id, listing_id, variant_id, buyer_id, seller_id, item_snapshot, currency, "
            "subtotal_minor, shipping_minor, tax_minor, total_minor, shipping_address, status, confirmed_at, "
            "shipped_at, tracking_reference) VALUES (%s, %s, %s, %s, %s, %s, 'MYR', 900, 800, 0, 1700, %s, "
            "'confirmed', now(), now(), 'FIXTURE-1')",
            (order_id, listing_id, variant, buyer, seller, Jsonb(snapshot), Jsonb(address)),
        )
        connection.execute(
            "INSERT INTO collectvault.reservations (order_id, listing_id, status, provider_expires_at, closed_at) "
            "VALUES (%s, %s, 'consumed', date_trunc('second', now()), now())", (order_id, listing_id),
        )


def test_empty_database_upgrades_to_0006_and_the_grant_is_reversible():
    with scratch_database() as url:
        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD
        assert column_rights(url) == {column: column in EDITABLE for column in EDITABLE + FIXED}
        with connect(url) as connection:
            assert not connection.execute(
                "SELECT has_table_privilege('collectvault_api', 'collectvault.users', 'DELETE, TRUNCATE')"
            ).fetchone()[0]
            for role in ("anon", "authenticated"):
                if connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                    assert not connection.execute(
                        "SELECT has_table_privilege(%s, 'collectvault.users', 'SELECT, INSERT, UPDATE, DELETE')",
                        (role,),
                    ).fetchone()[0]

        alembic(url, "downgrade", PREVIOUS)
        assert revision(url) == PREVIOUS
        assert not any(column_rights(url).values())
        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD and column_rights(url)["display_name"]


def test_populated_0005_database_keeps_every_row():
    with scratch_database() as url:
        alembic(url, "upgrade", PREVIOUS)
        populate_phase3(url)
        populate_checkout(url)
        before = all_rows(url)
        assert before["users"][0] == 3 and before["orders"][0] == before["reservations"][0] == 1

        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD and all_rows(url) == before
        alembic(url, "downgrade", PREVIOUS)
        assert all_rows(url) == before
        alembic(url, "upgrade", HEAD)
        assert revision(url) == HEAD and all_rows(url) == before


def test_runtime_login_changes_only_the_name_after_0006():
    with scratch_database() as url:
        alembic(url, "upgrade", HEAD)
        populate_phase3(url)
        with connect(url) as connection:
            member = connection.execute(
                "SELECT id FROM collectvault.users WHERE display_name = 'Fixture buyer'"
            ).fetchone()[0]
        with psycopg.connect(runtime_url(url)) as api:
            assert api.execute("SELECT current_user").fetchone()[0] == "collectvault_api"
            for statement in (
                "UPDATE collectvault.users SET is_moderator = true WHERE id = %s",
                "UPDATE collectvault.users SET status = 'disabled' WHERE id = %s",
                "UPDATE collectvault.users SET id = gen_random_uuid() WHERE id = %s",
                "UPDATE collectvault.users SET created_at = now() WHERE id = %s",
                "DELETE FROM collectvault.users WHERE id = %s",
            ):
                with pytest.raises(errors.InsufficientPrivilege):
                    api.execute(statement, (member,))
                api.rollback()
            api.execute(
                "UPDATE collectvault.users SET display_name = 'Renamed fixture', updated_at = now() WHERE id = %s",
                (member,),
            )
            api.commit()
        with connect(url) as connection:
            assert connection.execute(
                "SELECT display_name, status, is_moderator FROM collectvault.users WHERE id = %s", (member,),
            ).fetchone() == ("Renamed fixture", "active", False)


@pytest.mark.parametrize("populated", [False, True])
def test_0007_rate_windows_preserves_rows_and_keeps_the_budget_private(populated):
    with scratch_database() as url:
        before = None
        if populated:
            alembic(url, "upgrade", HEAD)
            populate_phase3(url)
            populate_checkout(url)
            before = all_rows(url)
        alembic(url, "upgrade", "head")
        assert revision(url) == "0007_rate_windows"
        if before is not None:
            assert all_rows(url) == before

        table = "collectvault.rate_windows"
        with psycopg.connect(runtime_url(url)) as api:
            api.execute(f"INSERT INTO {table} VALUES ('checkout_quote', %s, ARRAY[clock_timestamp()])", (uuid4(),))
            assert api.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
            with pytest.raises(errors.InsufficientPrivilege), api.transaction():
                api.execute(f"DELETE FROM {table}")
        with connect(url) as connection:
            for role in ("anon", "authenticated"):
                if connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                    assert not connection.execute(
                        "SELECT has_table_privilege(%s, %s, 'SELECT,INSERT,UPDATE,DELETE')", (role, table),
                    ).fetchone()[0]
        alembic(url, "downgrade", HEAD)
        with connect(url) as connection:
            assert connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None
        if before is not None:
            assert all_rows(url) == before
        alembic(url, "upgrade", "head")
        assert revision(url) == "0007_rate_windows"
