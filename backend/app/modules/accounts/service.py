from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Boolean, Column, DateTime, Engine, MetaData, String, Table, Uuid, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.errors import ApiError
from app.integrations.supabase_auth import SupabaseAuth


class Account(BaseModel):
    id: UUID
    display_name: str = Field(min_length=1, max_length=60)
    is_moderator: bool


DisplayName = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=60, pattern=r"^[^\x00-\x1f\x7f]*$",
)]


class AccountUpdate(BaseModel):
    """The member's own editable field. Identity, status and the moderator flag are not editable here."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"display_name": "Demo Collector"}]})

    display_name: DisplayName


users = Table(
    "users",
    MetaData(),
    Column("id", Uuid, primary_key=True),
    Column("display_name", String(60)),
    Column("status", String),
    Column("is_moderator", Boolean),
    Column("updated_at", DateTime(timezone=True)),
    schema="collectvault",
)


def resolve_account(database: Engine, auth: SupabaseAuth, token: str) -> Account:
    subject = auth.verify(token)
    query = select(users).where(users.c.id == subject)
    with database.connect() as connection:
        account = connection.execute(query).mappings().one_or_none()

    if account is None:
        auth.confirm_email(token, subject)
        # The winner's row remains authoritative if first requests race.
        with database.begin() as connection:
            connection.execute(
                insert(users)
                .values(id=subject, display_name=f"Collector {subject.hex[:12]}")
                .on_conflict_do_nothing(index_elements=[users.c.id])
            )
            account = connection.execute(query).mappings().one()

    if account["status"] == "disabled":
        raise ApiError(403, "ACCOUNT_DISABLED", "This account is disabled.")
    return Account(
        id=account["id"],
        display_name=account["display_name"],
        is_moderator=account["is_moderator"],
    )


def rename_account(database: Engine, account: Account, display_name: str) -> Account:
    """Change the caller's own display name in one statement.

    The row is matched by the verified caller's ID and active status only, so an account disabled after
    sign-in is still refused. The runtime login may update only display_name and updated_at (0006).
    """
    with database.begin() as connection:
        row = connection.execute(
            update(users)
            .where(users.c.id == account.id, users.c.status == "active")
            .values(display_name=display_name, updated_at=func.now())
            .returning(users.c.id, users.c.display_name, users.c.is_moderator)
        ).mappings().one_or_none()
    if row is None:
        raise ApiError(403, "ACCOUNT_DISABLED", "This account is disabled.")
    return Account(id=row["id"], display_name=row["display_name"], is_moderator=row["is_moderator"])
