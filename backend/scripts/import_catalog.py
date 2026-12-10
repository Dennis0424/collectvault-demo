"""Import a validated, versioned catalogue and its illustrative observations."""

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid5

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, ValidationError, field_validator
from sqlalchemy.engine import make_url

from app.db import postgres_engine
from app.modules.catalog.service import CURRENCY, MAX_AMOUNT, PRICE_SOURCE, Condition
from app.modules.catalog.tables import card_sets, catalog_items, item_variants, price_points


DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "catalog-demo-v1.json"
CATALOGUE_NAMESPACE = UUID("a551c9dd-3519-42e9-b322-a21360a1e83b")
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(_[a-z0-9]+)*$", max_length=64)]
CollectorNumber = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=32)]


class FixtureModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class FixturePoint(FixtureModel):
    condition: Condition
    observed_on: date
    amount_minor: Annotated[int, Field(ge=0, le=MAX_AMOUNT)]

    @field_validator("amount_minor")
    def check_minimum(cls, value: int) -> int:
        if 0 < value < 200:
            raise ValueError("Use zero or at least 200 sen.")
        return value


class FixtureVariant(FixtureModel):
    finish: Key
    rarity: Name | None
    image_url: HttpUrl | None
    prices: list[FixturePoint]


class FixtureCard(FixtureModel):
    collector_number: CollectorNumber
    name: Name
    variants: Annotated[list[FixtureVariant], Field(min_length=1)]


class FixtureSet(FixtureModel):
    source_key: Key
    name: Name
    released_on: date | None
    cards: Annotated[list[FixtureCard], Field(min_length=1)]


class CatalogueFixture(FixtureModel):
    version: Annotated[str, StringConstraints(pattern=r"^catalog-demo-v[1-9][0-9]*$")]
    description: Name
    sets: Annotated[list[FixtureSet], Field(min_length=1)]


def import_fixture(engine: sa.Engine, fixture: CatalogueFixture, *, dry_run: bool) -> dict:
    tables = (card_sets, catalog_items, item_variants, price_points)
    counts = {table.name: dict.fromkeys(("inserted", "updated", "unchanged"), 0) for table in tables}
    seen = set()

    with engine.begin() as connection:
        connection.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext('collectvault.catalogue.import'))"))

        def upsert(table, identity: dict, data: dict) -> UUID:
            stable_key = json.dumps([table.name, *identity.values()], default=str, separators=(",", ":"))
            if stable_key in seen:
                raise ValueError(f"Duplicate stable key in {table.name}.")
            seen.add(stable_key)
            existing = connection.execute(
                sa.select(table.c.id, *(table.c[key] for key in data)).filter_by(**identity)
            ).mappings().one_or_none()
            if existing is None:
                row_id = uuid5(CATALOGUE_NAMESPACE, stable_key)
                counts[table.name]["inserted"] += 1
                if not dry_run:
                    connection.execute(table.insert().values(id=row_id, **identity, **data))
                return row_id

            if any(existing[key] != value for key, value in data.items()):
                counts[table.name]["updated"] += 1
                if not dry_run:
                    connection.execute(
                        table.update().where(table.c.id == existing["id"]).values(**data, updated_at=sa.func.now())
                    )
            else:
                counts[table.name]["unchanged"] += 1
            return existing["id"]

        for card_set in fixture.sets:
            set_id = upsert(
                card_sets, {"source_key": card_set.source_key},
                {"name": card_set.name, "released_on": card_set.released_on},
            )
            for card in card_set.cards:
                card_id = upsert(
                    catalog_items, {"set_id": set_id, "collector_number": card.collector_number},
                    {"name": card.name},
                )
                for variant in card.variants:
                    image_url = str(variant.image_url) if variant.image_url is not None else None
                    variant_id = upsert(
                        item_variants, {"catalog_item_id": card_id, "language": "en", "finish": variant.finish},
                        {"rarity": variant.rarity, "image_url": image_url},
                    )
                    for point in variant.prices:
                        upsert(
                            price_points,
                            {
                                "variant_id": variant_id, "condition": point.condition, "currency": CURRENCY,
                                "source": PRICE_SOURCE, "observed_on": point.observed_on,
                            },
                            {"amount_minor": point.amount_minor},
                        )
    return {"version": fixture.version, "dry_run": dry_run, "tables": counts}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE, help="Versioned fixture JSON.")
    parser.add_argument("--dry-run", action="store_true", help="Report changes without changing the database.")
    args = parser.parse_args()

    try:
        fixture = CatalogueFixture.model_validate_json(args.fixture.read_bytes())
        database_url = os.environ["COLLECTVAULT_MIGRATION_DATABASE_URL"]
        url = make_url(database_url)
        # A disposable loopback stack can name its own port. The default stays the project-local listener.
        local_port = int(os.environ.get("COLLECTVAULT_LOCAL_DB_PORT", "54322"))
        if (
            url.host not in {"127.0.0.1", "::1"}
            or url.port != local_port
            or url.username != "collectvault_migrator"
            or {"host", "hostaddr", "port", "service"} & url.query.keys()
        ):
            raise ValueError(f"Use the project-local migration login on PostgreSQL port {local_port}.")
        engine = postgres_engine(database_url)
        try:
            report = import_fixture(engine, fixture, dry_run=args.dry_run)
        finally:
            engine.dispose()
    except ValidationError as exc:
        for issue in exc.errors(include_input=False):
            location = ".".join(map(str, issue["loc"]))
            print(f"Rejected fixture field {location}: {issue['msg']}", file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, KeyError, sa.exc.SQLAlchemyError):
        raise SystemExit("Could not read the fixture or use the local migration database.") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
