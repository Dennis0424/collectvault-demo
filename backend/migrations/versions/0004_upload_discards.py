"""Record an owner's final discard before any image claim has been made."""

import sqlalchemy as sa
from alembic import op

revision = "0004_upload_discards"
down_revision = "0003_marketplace"
branch_labels = None
depends_on = None

SCHEMA = "collectvault"
TABLE = "listing_upload_discards"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("listing_id", sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.listings.id", ondelete="RESTRICT")),
        sa.Column("client_upload_id", sa.Uuid()),
        sa.PrimaryKeyConstraint("listing_id", "client_upload_id"),
        schema=SCHEMA,
    )
    op.execute(f"REVOKE ALL ON {SCHEMA}.{TABLE} FROM PUBLIC")
    browser_roles = op.get_bind().execute(
        sa.text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
    ).scalars()
    for role in browser_roles:
        op.execute(f"REVOKE ALL ON {SCHEMA}.{TABLE} FROM {role}")
    op.execute(f"GRANT SELECT, INSERT ON {SCHEMA}.{TABLE} TO collectvault_api")


def downgrade():
    op.drop_table(TABLE, schema=SCHEMA)
