"""Add private marketplace inventory, image leases and moderation audit."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003_marketplace"
down_revision = "0002_catalog_vault"
branch_labels = None
depends_on = None
SCHEMA = "collectvault"
TABLES = ("listings", "listing_images", "audit_events")


def foreign_id(name, table, *, nullable=False):
    return sa.Column(
        name, sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.{table}.id", ondelete="RESTRICT"),
        nullable=nullable,
    )


def timestamp(name, *, nullable=False):
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=nullable,
        server_default=None if nullable else sa.func.now(),
    )


def upgrade():
    op.create_table(
        "listings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        foreign_id("seller_id", "users"),
        foreign_id("variant_id", "item_variants"),
        sa.Column("condition", sa.Text(), nullable=False),
        sa.Column("price_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False, server_default="MYR"),
        sa.Column("description", sa.String(1000)),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        timestamp("created_at"), timestamp("updated_at"),
        sa.CheckConstraint("condition IN ('NM', 'LP', 'MP', 'HP', 'DMG')", name="listing_condition"),
        sa.CheckConstraint("price_minor BETWEEN 200 AND 100000000", name="listing_price"),
        sa.CheckConstraint("currency = 'MYR'", name="listing_currency"),
        sa.CheckConstraint("status IN ('draft', 'active', 'paused', 'moderated', 'sold')", name="listing_status"),
        sa.CheckConstraint("version > 0", name="listing_version"),
        schema=SCHEMA,
    )
    op.create_table(
        "listing_images",
        foreign_id("listing_id", "listings"),
        sa.Column("client_upload_id", sa.Uuid(), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False, unique=True),
        sa.Column("upload_sha256", sa.String(64), nullable=False),
        sa.Column("object_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("lease_token", sa.Uuid()),
        timestamp("lease_until", nullable=True),
        timestamp("created_at"),
        sa.PrimaryKeyConstraint("listing_id", "client_upload_id"),
        sa.CheckConstraint(
            "upload_sha256 ~ '^[0-9a-f]{64}$' AND object_sha256 ~ '^[0-9a-f]{64}$'",
            name="listing_image_hashes",
        ),
        sa.CheckConstraint("position BETWEEN 1 AND 4", name="listing_image_position"),
        sa.CheckConstraint(
            "CASE WHEN status = 'pending' THEN lease_token IS NOT NULL AND lease_until IS NOT NULL "
            "ELSE status IN ('ready', 'removed') AND lease_token IS NULL AND lease_until IS NULL END",
            name="listing_image_status_lease",
        ),
        schema=SCHEMA,
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        foreign_id("actor_id", "users", nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        timestamp("created_at"),
        sa.Column("details", JSONB(), nullable=False),
        schema=SCHEMA,
    )
    for name, columns, predicate in (
        ("ix_listing_active_newest", [sa.text("created_at DESC"), sa.text("id DESC")], "status = 'active'"),
        ("ix_listing_active_price", ["price_minor", "id"], "status = 'active'"),
        ("ix_listing_seller_newest", ["seller_id", sa.text("created_at DESC"), sa.text("id DESC")], None),
        ("ix_listing_variant_condition", ["variant_id", "condition"], None),
    ):
        op.create_index(
            name, "listings", columns, schema=SCHEMA,
            postgresql_where=sa.text(predicate) if predicate else None,
        )
    op.create_index(
        "ix_listing_image_live_position", "listing_images", ["listing_id", "position"],
        unique=True, postgresql_where=sa.text("status IN ('pending', 'ready')"), schema=SCHEMA,
    )
    op.create_index(
        "ix_listing_image_cleanup", "listing_images", ["listing_id", "client_upload_id"],
        postgresql_where=sa.text("status IN ('pending', 'removed')"), schema=SCHEMA,
    )
    op.create_index("ix_audit_actor", "audit_events", ["actor_id"], schema=SCHEMA)
    op.create_index("ix_audit_target", "audit_events", ["target_type", "target_id"], schema=SCHEMA)

    private = ", ".join(f"{SCHEMA}.{name}" for name in TABLES)
    op.execute(f"REVOKE ALL ON {private} FROM PUBLIC")
    browser_roles = op.get_bind().execute(
        sa.text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
    ).scalars()
    for role in browser_roles:
        op.execute(f"REVOKE ALL ON {private} FROM {role}")
    op.execute("GRANT SELECT ON collectvault.listings, collectvault.listing_images TO collectvault_api")
    op.execute(
        "GRANT INSERT (id, seller_id, variant_id, condition, price_minor, description), "
        "UPDATE (condition, price_minor, description, status, version, updated_at) "
        "ON collectvault.listings TO collectvault_api"
    )
    op.execute(
        "GRANT INSERT, UPDATE (status, lease_token, lease_until) ON collectvault.listing_images TO collectvault_api"
    )
    op.execute("GRANT INSERT ON collectvault.audit_events TO collectvault_api")


def downgrade():
    for table in reversed(TABLES):
        op.drop_table(table, schema=SCHEMA)
