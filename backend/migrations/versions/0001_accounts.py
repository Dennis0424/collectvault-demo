"""Create the private account table and application grants."""

import sqlalchemy as sa
from alembic import op


revision = "0001_accounts"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE ALL ON SCHEMA collectvault FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA collectvault TO collectvault_api")
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("display_name", sa.String(60), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column("is_moderator", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("char_length(display_name) BETWEEN 1 AND 60", name="users_display_name_length"),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="users_status_allowed"),
        schema="collectvault",
    )
    op.execute("REVOKE ALL ON collectvault.users FROM PUBLIC")
    browser_roles = op.get_bind().execute(
        sa.text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
    ).scalars()
    for role in browser_roles:
        # The query produces only these two fixed role names.
        op.execute(f"REVOKE ALL ON SCHEMA collectvault FROM {role}")
        op.execute(f"REVOKE ALL ON collectvault.users FROM {role}")
    op.execute("GRANT SELECT ON collectvault.users TO collectvault_api")
    op.execute("GRANT INSERT (id, display_name) ON collectvault.users TO collectvault_api")


def downgrade() -> None:
    op.drop_table("users", schema="collectvault")
    op.execute("REVOKE USAGE ON SCHEMA collectvault FROM collectvault_api")
