import re
from datetime import date
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, HttpUrl
from sqlalchemy.engine import Connection, RowMapping

from app.errors import ApiError
from app.modules.catalog.tables import card_sets, catalog_items, item_variants, price_points


type Condition = Literal["NM", "LP", "MP", "HP", "DMG"]
CURRENCY = "MYR"
PRICE_SOURCE = "demo_seed"
MAX_AMOUNT = 100_000_000
utc_today = sa.cast(sa.func.timezone("UTC", sa.func.now()), sa.Date)
text_config = sa.literal_column("'simple'::regconfig")
card_name_key = sa.func.lower(catalog_items.c.name)
variant_columns = (
    item_variants.c.id.label("variant_id"),
    item_variants.c.language,
    item_variants.c.finish,
    item_variants.c.rarity,
    item_variants.c.image_url,
    catalog_items.c.name.label("card_name"),
    catalog_items.c.collector_number,
    card_sets.c.id.label("set_id"),
    card_sets.c.name.label("set_name"),
    card_sets.c.released_on,
)
variant_join = item_variants.join(catalog_items).join(card_sets)


class CardSet(BaseModel):
    id: UUID
    name: str
    released_on: date | None


class Variant(BaseModel):
    id: UUID
    card_name: str
    set: CardSet
    collector_number: str
    language: Literal["en"]
    finish: str
    rarity: str | None
    image_url: HttpUrl | None


class PricePoint(BaseModel):
    amount_minor: int
    observed_on: date
    source: Literal["demo_seed"]


class PriceSeries(BaseModel):
    variant_id: UUID
    condition: Condition
    currency: Literal["MYR"]
    points: list[PricePoint]


def variant_from_row(row: RowMapping) -> Variant:
    return Variant(
        id=row["variant_id"], card_name=row["card_name"],
        set=CardSet(id=row["set_id"], name=row["set_name"], released_on=row["released_on"]),
        collector_number=row["collector_number"], language=row["language"],
        finish=row["finish"], rarity=row["rarity"], image_url=row["image_url"],
    )


def require_variant(connection: Connection, variant_id: UUID) -> Variant:
    row = connection.execute(
        sa.select(*variant_columns).select_from(variant_join).where(item_variants.c.id == variant_id)
    ).mappings().one_or_none()
    if row is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found.")
    return variant_from_row(row)


def catalogue_search(query: str):
    terms = re.findall(r"[^\W_]+", query)
    predicates = [
        sa.func.lower(card_sets.c.name).contains(query, autoescape=True),
        sa.func.lower(catalog_items.c.collector_number) == query,
    ]
    if terms:
        predicates.append(
            sa.func.to_tsvector(text_config, card_name_key).op("@@")(
                sa.func.plainto_tsquery(text_config, " ".join(terms))
            )
        )
    return sa.or_(*predicates)


def matching_prices(variant_id, condition):
    return (
        price_points.c.variant_id == variant_id,
        price_points.c.condition == condition,
        price_points.c.currency == CURRENCY,
        price_points.c.source == PRICE_SOURCE,
    )
