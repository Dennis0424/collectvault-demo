"""Add the private catalogue, illustrative reference prices and vault copies."""

import sqlalchemy as sa
from alembic import op


revision = "0002_catalog_vault"
down_revision = "0001_accounts"
branch_labels = None
depends_on = None

SCHEMA = "collectvault"
CONDITIONS = "condition IN ('NM', 'LP', 'MP', 'HP', 'DMG')"
TABLES = ("card_sets", "catalog_items", "item_variants", "price_points", "vault_items")


def _id():
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _timestamps():
    return (
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def _foreign_id(name, table):
    return sa.Column(
        name, sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.{table}.id", ondelete="RESTRICT"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "card_sets", _id(),
        sa.Column("source_key", sa.Text(), nullable=False, unique=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("released_on", sa.Date()),
        *_timestamps(), schema=SCHEMA,
    )
    op.create_table(
        "catalog_items", _id(), _foreign_id("set_id", "card_sets"),
        sa.Column("collector_number", sa.String(32), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.CheckConstraint("char_length(collector_number) BETWEEN 1 AND 32", name="catalog_collector_number_length"),
        sa.UniqueConstraint("set_id", "collector_number", name="catalog_item_identity"),
        *_timestamps(), schema=SCHEMA,
    )
    op.create_table(
        "item_variants", _id(), _foreign_id("catalog_item_id", "catalog_items"),
        sa.Column("language", sa.Text(), nullable=False),
        sa.Column("finish", sa.Text(), nullable=False),
        sa.Column("rarity", sa.Text()),
        sa.Column("image_url", sa.Text()),
        sa.CheckConstraint("language = 'en'", name="catalog_variant_language"),
        sa.CheckConstraint("finish ~ '^[a-z0-9]+(_[a-z0-9]+)*$'", name="catalog_variant_finish"),
        sa.UniqueConstraint("catalog_item_id", "language", "finish", name="catalog_variant_identity"),
        *_timestamps(), schema=SCHEMA,
    )
    op.create_table(
        "price_points", _id(), _foreign_id("variant_id", "item_variants"),
        sa.Column("condition", sa.Text(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("observed_on", sa.Date(), nullable=False),
        sa.CheckConstraint(CONDITIONS, name="price_condition"),
        sa.CheckConstraint("currency = 'MYR'", name="price_currency"),
        sa.CheckConstraint("source = 'demo_seed'", name="price_source"),
        sa.CheckConstraint("amount_minor = 0 OR amount_minor BETWEEN 200 AND 100000000", name="price_amount"),
        sa.UniqueConstraint("variant_id", "condition", "currency", "source", "observed_on", name="price_point_identity"),
        *_timestamps(), schema=SCHEMA,
    )
    op.create_table(
        "vault_items", _id(), _foreign_id("owner_id", "users"), _foreign_id("variant_id", "item_variants"),
        sa.Column("condition", sa.Text(), nullable=False),
        sa.Column("acquisition_cost_minor", sa.BigInteger()),
        sa.Column("note", sa.String(500)),
        sa.CheckConstraint(CONDITIONS, name="vault_condition"),
        sa.CheckConstraint("acquisition_cost_minor BETWEEN 0 AND 100000000", name="vault_acquisition_cost"),
        *_timestamps(), schema=SCHEMA,
    )
    op.create_index("ix_card_sets_name_id", "card_sets", ["name", "id"], schema=SCHEMA)
    op.create_index("ix_catalog_collector_number", "catalog_items", [sa.text("lower(collector_number)")], schema=SCHEMA)
    op.create_index(
        "ix_catalog_card_name_search", "catalog_items",
        [sa.text("to_tsvector('simple'::regconfig, lower(name))")],
        schema=SCHEMA, postgresql_using="gin",
    )
    op.create_index(
        "ix_catalog_normalized_card_name", "catalog_items", [sa.text("lower(name)")], schema=SCHEMA
    )
    op.create_index(
        "ix_price_variant_condition_date", "price_points",
        ["variant_id", "condition", "currency", sa.text("observed_on DESC")], schema=SCHEMA,
    )
    op.create_index(
        "ix_vault_owner_newest", "vault_items",
        ["owner_id", sa.text("created_at DESC"), sa.text("id DESC")], schema=SCHEMA,
    )
    op.create_index("ix_vault_variant_id", "vault_items", ["variant_id"], schema=SCHEMA)
    catalogue = ", ".join(f"{SCHEMA}.{name}" for name in TABLES[:-1])
    private = f"{SCHEMA}.vault_items"
    op.execute(f"REVOKE ALL ON {catalogue}, {private} FROM PUBLIC")
    browser_roles = op.get_bind().execute(
        sa.text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
    ).scalars()
    for role in browser_roles:
        op.execute(f"REVOKE ALL ON {catalogue}, {private} FROM {role}")
    op.execute(f"GRANT SELECT ON {catalogue} TO collectvault_api")
    op.execute(f"GRANT SELECT, DELETE ON {private} TO collectvault_api")
    op.execute(
        f"GRANT INSERT (id, owner_id, variant_id, condition, acquisition_cost_minor, note) "
        f"ON {private} TO collectvault_api"
    )
    op.execute(
        f"GRANT UPDATE (condition, acquisition_cost_minor, note, updated_at) ON {private} TO collectvault_api"
    )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table, schema=SCHEMA)
