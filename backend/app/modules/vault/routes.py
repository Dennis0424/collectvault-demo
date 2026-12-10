from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from typing_extensions import TypedDict

from app.dependencies import Cursor, Db, Member
from app.errors import ApiError, PRIVATE_HEADERS, invalid_field, response_contract
from app.modules.catalog.service import (
    CURRENCY,
    MAX_AMOUNT,
    Condition,
    Variant,
    matching_prices,
    require_variant,
    utc_today,
    variant_columns,
    variant_from_row,
    variant_join,
)
from app.modules.catalog.tables import item_variants, price_points
from app.paging import Page, PageInput


Cost = Annotated[int, Field(strict=True, ge=0, le=MAX_AMOUNT)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class VaultCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: UUID
    condition: Condition
    acquisition_cost_minor: Cost | None = None
    note: Note | None = None


class VaultPatch(TypedDict, total=False):
    __pydantic_config__ = ConfigDict(extra="forbid", json_schema_extra={"minProperties": 1})

    condition: Condition
    acquisition_cost_minor: Cost | None
    note: Note | None


class VaultItem(BaseModel):
    id: UUID
    variant: Variant
    condition: Condition
    acquisition_cost_minor: int | None
    note: str | None
    created_at: datetime

    @field_validator("created_at")
    def normalize_created_at(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)


class VaultSummary(BaseModel):
    currency: Literal["MYR"]
    total_items: int
    priced_items: int
    unpriced_items: int
    estimated_value_minor: int | None
    known_cost_items: int
    known_cost_minor: int | None
    as_of: datetime

    @field_validator("as_of")
    def normalize_as_of(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)


vault_items = sa.Table(
    "vault_items", sa.MetaData(),
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("owner_id", sa.Uuid),
    sa.Column("variant_id", sa.Uuid),
    sa.Column("condition", sa.Text),
    sa.Column("acquisition_cost_minor", sa.BigInteger),
    sa.Column("note", sa.String(500)),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
    schema="collectvault",
)

copy_columns = (
    vault_items.c.id, vault_items.c.condition, vault_items.c.acquisition_cost_minor,
    vault_items.c.note, vault_items.c.created_at,
)
router = APIRouter(
    prefix="/vault", tags=["Vault"], responses=response_contract(401, 403, 500, 503, private=True)
)


def own_copy(owner_id: UUID, copy_id: UUID):
    return (vault_items.c.owner_id == owner_id, vault_items.c.id == copy_id)


@router.get(
    "/items", operation_id="listVaultItems",
    responses={200: {"headers": PRIVATE_HEADERS}} | response_contract(400, 422, private=True),
)
def list_items(member: Member, db: Db, codec: Cursor, page: Annotated[PageInput, Query()]) -> Page[VaultItem]:
    scope = ["vault_items", "newest", str(member.id)]
    order_key = sa.tuple_(vault_items.c.created_at, vault_items.c.id)
    query = sa.select(*copy_columns, *variant_columns).select_from(
        vault_items.join(variant_join, vault_items.c.variant_id == item_variants.c.id)
    ).where(vault_items.c.owner_id == member.id)
    if page.cursor is not None:
        raw_time, row_id = codec.decode(page.cursor, scope)
        query = query.where(order_key < sa.tuple_(datetime.fromisoformat(raw_time), row_id))
    with db.connect() as connection:
        rows = connection.execute(
            query.order_by(vault_items.c.created_at.desc(), vault_items.c.id.desc()).limit(page.limit + 1)
        ).mappings().all()
    items = [
        VaultItem(
            id=row["id"], variant=variant_from_row(row), condition=row["condition"],
            acquisition_cost_minor=row["acquisition_cost_minor"], note=row["note"], created_at=row["created_at"],
        )
        for row in rows[:page.limit]
    ]
    next_cursor = codec.encode(scope, items[-1].created_at, items[-1].id) if len(rows) > page.limit else None
    return Page(items=items, next_cursor=next_cursor)


@router.post(
    "/items", status_code=201, operation_id="createVaultItem",
    responses={201: {"headers": PRIVATE_HEADERS}} | response_contract(404, 422, private=True),
)
def create_item(member: Member, db: Db, body: VaultCreate) -> VaultItem:
    with db.begin() as connection:
        variant = require_variant(connection, body.variant_id)
        row = connection.execute(
            vault_items.insert()
            .values(id=uuid4(), owner_id=member.id, **body.model_dump())
            .returning(*copy_columns)
        ).mappings().one()
    return VaultItem(variant=variant, **row)


@router.patch(
    "/items/{id}", operation_id="updateVaultItem",
    responses={200: {"headers": PRIVATE_HEADERS}} | response_contract(404, 422, private=True),
)
def update_item(id: UUID, member: Member, db: Db, body: VaultPatch) -> VaultItem:
    if not body:
        raise invalid_field("body", "", "Provide at least one editable field.")
    with db.begin() as connection:
        row = connection.execute(
            vault_items.update()
            .where(*own_copy(member.id, id))
            .values(**body, updated_at=sa.func.now())
            .returning(*copy_columns, vault_items.c.variant_id)
        ).mappings().one_or_none()
        if row is None:
            raise ApiError(404, "NOT_FOUND", "Resource not found.")
        variant = require_variant(connection, row["variant_id"])
    return VaultItem(variant=variant, **{column.key: row[column.key] for column in copy_columns})


@router.delete(
    "/items/{id}", status_code=204, operation_id="deleteVaultItem", response_class=Response,
    responses={204: {"headers": PRIVATE_HEADERS}} | response_contract(404, 422, private=True),
)
def delete_item(id: UUID, member: Member, db: Db) -> Response:
    with db.begin() as connection:
        removed = connection.execute(
            vault_items.delete().where(*own_copy(member.id, id)).returning(vault_items.c.id)
        ).scalar_one_or_none()
        if removed is None:
            raise ApiError(404, "NOT_FOUND", "Resource not found.")
    return Response(status_code=204)


@router.get("/summary", operation_id="getVaultSummary", responses={200: {"headers": PRIVATE_HEADERS}})
def get_summary(member: Member, db: Db) -> VaultSummary:
    latest_price = (
        sa.select(price_points.c.amount_minor)
        .where(
            *matching_prices(vault_items.c.variant_id, vault_items.c.condition),
            price_points.c.observed_on.between(utc_today - 30, utc_today),
        )
        .order_by(price_points.c.observed_on.desc())
        .limit(1)
        .lateral()
    )
    query = (
        sa.select(
            sa.func.count().label("total_items"),
            sa.func.count(latest_price.c.amount_minor).label("priced_items"),
            sa.func.sum(latest_price.c.amount_minor).label("estimated_value_minor"),
            sa.func.count(vault_items.c.acquisition_cost_minor).label("known_cost_items"),
            sa.func.sum(vault_items.c.acquisition_cost_minor).label("known_cost_minor"),
            sa.func.now().label("as_of"),
        )
        .select_from(vault_items.outerjoin(latest_price, sa.true()))
        .where(vault_items.c.owner_id == member.id)
    )
    with db.connect() as connection:
        totals = connection.execute(query).mappings().one()
    return VaultSummary(
        currency=CURRENCY, unpriced_items=totals["total_items"] - totals["priced_items"], **totals
    )
