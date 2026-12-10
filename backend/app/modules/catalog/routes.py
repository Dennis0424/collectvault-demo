import re
from datetime import date, timedelta
from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BeforeValidator, StringConstraints

from app.dependencies import Cursor, Db
from app.errors import REQUEST_ID_HEADER, response_contract, invalid_field
from app.modules.catalog.service import (
    CURRENCY,
    CardSet,
    Condition,
    PricePoint,
    PriceSeries,
    Variant,
    card_name_key,
    catalogue_search,
    matching_prices,
    require_variant,
    utc_today,
    variant_columns,
    variant_from_row,
    variant_join,
)
from app.modules.catalog.tables import card_sets, item_variants, price_points
from app.paging import Page, PageInput
from app.public_browse import admit_public_read


router = APIRouter(
    prefix="/catalog", tags=["Catalogue"], dependencies=[Depends(admit_public_read)],
    responses=response_contract(429, private=True),
)
read_headers = {200: {"headers": REQUEST_ID_HEADER}}
search_query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class VariantPageInput(PageInput):
    q: search_query | None = None
    set_id: UUID | None = None


def iso_date(value) -> date:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise ValueError("Use an ISO calendar date.")
    return date.fromisoformat(value)


IsoDate = Annotated[date, BeforeValidator(iso_date)]


@router.get("/sets", operation_id="listCardSets", responses=read_headers | response_contract(400, 422, 500, 503))
def list_sets(db: Db, codec: Cursor, page: Annotated[PageInput, Query()]) -> Page[CardSet]:
    scope = ["sets", "name_asc"]
    key = sa.tuple_(card_sets.c.name, card_sets.c.id)
    query = sa.select(card_sets.c.id, card_sets.c.name, card_sets.c.released_on)
    if page.cursor is not None:
        query = query.where(key > sa.tuple_(*codec.decode(page.cursor, scope)))
    with db.connect() as connection:
        rows = connection.execute(query.order_by(card_sets.c.name, card_sets.c.id).limit(page.limit + 1)).mappings().all()
    items = [CardSet.model_validate(row) for row in rows[:page.limit]]
    next_cursor = codec.encode(scope, items[-1].name, items[-1].id) if len(rows) > page.limit else None
    return Page(items=items, next_cursor=next_cursor)


@router.get("/variants", operation_id="listCatalogVariants", responses=read_headers | response_contract(400, 422, 500, 503))
def list_variants(db: Db, codec: Cursor, page: Annotated[VariantPageInput, Query()]) -> Page[Variant]:
    search = page.q.lower() if page.q is not None else ""
    scope = ["variants", "normalized_name_asc", search, str(page.set_id or "")]
    query = sa.select(*variant_columns, card_name_key.label("sort_name")).select_from(variant_join)
    if page.set_id is not None:
        query = query.where(card_sets.c.id == page.set_id)
    if search:
        query = query.where(catalogue_search(search))
    if page.cursor is not None:
        query = query.where(sa.tuple_(card_name_key, item_variants.c.id) > sa.tuple_(*codec.decode(page.cursor, scope)))
    with db.connect() as connection:
        rows = connection.execute(
            query.order_by(card_name_key, item_variants.c.id).limit(page.limit + 1)
        ).mappings().all()
    items = [variant_from_row(row) for row in rows[:page.limit]]
    next_cursor = (
        codec.encode(scope, rows[page.limit - 1]["sort_name"], items[-1].id)
        if len(rows) > page.limit else None
    )
    return Page(items=items, next_cursor=next_cursor)


@router.get("/variants/{id}", operation_id="getCatalogVariant", responses=read_headers | response_contract(404, 422, 500, 503))
def get_variant(id: UUID, db: Db) -> Variant:
    with db.connect() as connection:
        return require_variant(connection, id)


@router.get("/variants/{id}/prices", operation_id="getVariantPrices", responses=read_headers | response_contract(404, 422, 500, 503))
def get_prices(
    id: UUID,
    db: Db,
    request: Request,
    condition: Condition,
    date_from: Annotated[IsoDate | None, Query(alias="from")] = None,
    date_to: Annotated[IsoDate | None, Query(alias="to")] = None,
) -> PriceSeries:
    if set(request.query_params) - {"condition", "from", "to"}:
        raise invalid_field("query", "", "Use only condition, from and to.")
    if (date_from is None) != (date_to is None):
        raise invalid_field("query", "from" if date_from is None else "to", "Provide both dates.")
    if date_from is not None and not 0 <= (date_to - date_from).days < 366:
        raise invalid_field("query", "to", "Use an ordered range of at most 366 calendar days.")

    with db.begin() as connection:
        require_variant(connection, id)
        if date_from is None:
            date_to = connection.scalar(sa.select(utc_today))
            date_from = date_to - timedelta(days=89)
        rows = connection.execute(
            sa.select(price_points.c.amount_minor, price_points.c.observed_on, price_points.c.source)
            .where(*matching_prices(id, condition), price_points.c.observed_on.between(date_from, date_to))
            .order_by(price_points.c.observed_on)
        ).mappings()
        points = [PricePoint.model_validate(row) for row in rows]
    return PriceSeries(variant_id=id, condition=condition, currency=CURRENCY, points=points)
