"""Let the API login change a member's display name, and nothing else on the account row.

Until now the runtime login could only read accounts and insert new ones. PATCH /me needs UPDATE on
display_name, and on updated_at so the change is dated. id, status, is_moderator and created_at stay
read-only for it. No table, row or constraint changes.
"""

from alembic import op

revision = "0006_account_names"
down_revision = "0005_checkout"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("GRANT UPDATE (display_name, updated_at) ON collectvault.users TO collectvault_api")


def downgrade():
    op.execute("REVOKE UPDATE (display_name, updated_at) ON collectvault.users FROM collectvault_api")
