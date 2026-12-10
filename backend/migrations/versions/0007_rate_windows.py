"""Add private PostgreSQL rate limit state for the hosted sandbox."""

import sqlalchemy as sa
from alembic import op

revision = "0007_rate_windows"
down_revision = "0006_account_names"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rate_windows",
        sa.Column("scope", sa.Text, primary_key=True),
        sa.Column("actor", sa.Uuid, primary_key=True),
        sa.Column("admitted_at", sa.ARRAY(sa.DateTime(timezone=True)), nullable=False),
        schema="collectvault",
    )
    op.execute("REVOKE ALL ON collectvault.rate_windows FROM PUBLIC")
    roles = op.get_bind().execute(
        sa.text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
    ).scalars()
    for role in roles:
        op.execute(f"REVOKE ALL ON collectvault.rate_windows FROM {role}")
    op.execute("GRANT SELECT, INSERT, UPDATE (admitted_at) ON collectvault.rate_windows TO collectvault_api")


def downgrade():
    op.drop_table("rate_windows", schema="collectvault")
