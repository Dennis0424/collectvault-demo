from datetime import datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.engine import Connection, Engine, RowMapping

from app.errors import ApiError
from app.integrations.supabase_storage import SupabaseStorage
from app.modules.accounts.service import users, Account
from app.modules.catalog.service import (
    catalogue_search, require_variant, variant_columns, variant_from_row, variant_join,
)
from app.modules.catalog.tables import card_sets, item_variants
from app.modules.checkout.holds import held_order_id, request_cancellation
from app.modules.checkout.tables import listing_is_held
from app.modules.marketplace.models import Listing, ListingPageInput, ManagedListing, Photo, SellerPageInput, Sort
from app.modules.marketplace.tables import audit_events, listing_images, listings
from app.paging import CursorCodec, Page, PageInput

edit_statuses = ("draft", "paused")
listing_columns = (
    listings.c.id, listings.c.seller_id, listings.c.status, listings.c.condition, listings.c.price_minor,
    listings.c.currency, listings.c.description, listings.c.version, listings.c.created_at,
)
ready_images = (
    sa.select(
        sa.func.jsonb_agg(aggregate_order_by(
            sa.func.jsonb_build_object(
                "upload_id", listing_images.c.client_upload_id,
                "position", listing_images.c.position,
                "object_key", listing_images.c.object_key,
            ),
            listing_images.c.position,
        )),
    )
    .where(listing_images.c.listing_id == listings.c.id, listing_images.c.status == "ready")
    .correlate(listings)
    .scalar_subquery()
)
listing_query = sa.select(
    *listing_columns, *variant_columns, users.c.display_name.label("seller_display_name"),
    ready_images.label("images"), listing_is_held(listings.c.id).label("held"),
).select_from(
    listings.join(variant_join, listings.c.variant_id == item_variants.c.id)
    .join(users, listings.c.seller_id == users.c.id)
)


def not_found() -> ApiError:
    return ApiError(404, "NOT_FOUND", "Resource not found.")


def invalid_state(message: str) -> ApiError:
    return ApiError(409, "INVALID_STATE", message)


def one_listing(connection: Connection, id: UUID, *filters) -> RowMapping:
    row = connection.execute(listing_query.where(listings.c.id == id, *filters)).mappings().one_or_none()
    if row is None:
        raise not_found()
    return row


def prepare_listings[ListingModel: (Listing, ManagedListing)](
    rows: list[RowMapping], storage: SupabaseStorage, model: type[ListingModel], *, connection: Connection | None = None,
):
    sign = storage.prepare_signing(
        [image["object_key"] for row in rows for image in (row["images"] or [])], public=model is Listing,
        connection=connection,
    )

    def render() -> list[ListingModel]:
        signed = sign()
        result = []
        for row in rows:
            # A pending checkout hold reports reserved, including on a moderated listing.
            fields = {column.key: row[column.key] for column in listing_columns}
            fields.update(
                variant=variant_from_row(row), seller_display_name=row["seller_display_name"],
                availability=(
                    "reserved" if row["held"] else "available" if row["status"] == "active" else "unavailable"
                ),
                photos=[
                    Photo(upload_id=image["upload_id"], position=image["position"], url=signed[image["object_key"]])
                    for image in (row["images"] or [])
                    if image["object_key"] in signed
                ],
            )
            result.append(model.model_validate(fields))
        return result

    return render


def public_query(page: ListingPageInput):
    search = page.q.lower() if page.q else ""
    scope = ["listings", page.sort, search, str(page.set_id or ""), str(page.variant_id or ""), page.condition or ""]
    query = listing_query.where(listings.c.status == "active", ~listing_is_held(listings.c.id))
    if search:
        query = query.where(catalogue_search(search))
    if page.set_id is not None:
        query = query.where(card_sets.c.id == page.set_id)
    if page.variant_id is not None:
        query = query.where(listings.c.variant_id == page.variant_id)
    if page.condition is not None:
        query = query.where(listings.c.condition == page.condition)
    return query, scope


def seller_query(page: SellerPageInput, seller_id: UUID):
    query = listing_query.where(listings.c.seller_id == seller_id)
    if page.status is not None:
        query = query.where(listings.c.status == page.status)
    return query, ["seller_listings", "newest", str(seller_id), page.status or ""]


def listing_page[ListingModel: (Listing, ManagedListing)](
    db: Engine, storage: SupabaseStorage, model: type[ListingModel], query: sa.Select,
    scope: list[str], page: PageInput, codec: CursorCodec, sort: Sort = "newest",
) -> Page[ListingModel]:
    key = listings.c.created_at if sort == "newest" else listings.c.price_minor
    ascending = sort == "price_asc"
    if page.cursor is not None:
        raw, id = codec.decode(page.cursor, scope)
        value = datetime.fromisoformat(raw) if sort == "newest" else int(raw)
        current = sa.tuple_(key, listings.c.id)
        boundary = sa.tuple_(value, id)
        query = query.where(current > boundary if ascending else current < boundary)
    order = (key, listings.c.id) if ascending else (key.desc(), listings.c.id.desc())
    with db.connect() as connection:
        rows = connection.execute(query.order_by(*order).limit(page.limit + 1)).mappings().all()
    visible = rows[:page.limit]
    cursor = None
    if len(rows) > page.limit:
        value = visible[-1][key.key]
        cursor = codec.encode(scope, value if sort == "newest" else str(value), visible[-1]["id"])
    return Page(items=prepare_listings(visible, storage, model)(), next_cursor=cursor)


def lock_listing(connection: Connection, id: UUID, seller_id: UUID | None = None) -> RowMapping:
    # The listing is the first lock for every inventory and media transition.
    query = sa.select(*listing_columns).where(listings.c.id == id)
    if seller_id is not None:
        query = query.where(listings.c.seller_id == seller_id)
    row = connection.execute(query.with_for_update()).mappings().one_or_none()
    if row is None:
        raise not_found()
    return row


def check_version(row: RowMapping, expected: int):
    if row["version"] != expected:
        raise ApiError(409, "VERSION_CONFLICT", "Refresh the listing before making changes.")


def refuse_hold(connection: Connection, id: UUID):
    # Read under the listing lock: every hold change also takes that lock first.
    if held_order_id(connection, id) is not None:
        raise invalid_state("This listing is reserved by a pending checkout.")


def change_listing(connection: Connection, id: UUID, **changes):
    connection.execute(listings.update().where(listings.c.id == id).values(
        **changes, version=listings.c.version + 1, updated_at=sa.func.now(),
    ))


def create_listing(connection: Connection, id: UUID, seller_id: UUID, body):
    require_variant(connection, body.variant_id)
    connection.execute(listings.insert().values(id=id, seller_id=seller_id, **body.model_dump()))
    return one_listing(connection, id)


def edit_listing(connection: Connection, id: UUID, seller_id: UUID, body):
    expected = body["expected_version"]
    edits = {key: value for key, value in body.items() if key != "expected_version"}
    row = lock_listing(connection, id, seller_id)
    check_version(row, expected)
    refuse_hold(connection, id)
    if row["status"] not in (*edit_statuses, "active") or (row["status"] == "active" and "condition" in edits):
        raise invalid_state("These fields cannot be edited in this listing state.")
    changes = {key: value for key, value in edits.items() if row[key] != value}
    if changes:
        change_listing(connection, id, **changes)
    return one_listing(connection, id)


def set_listing_state(connection: Connection, id: UUID, seller_id: UUID, expected: int, status: str):
    row = lock_listing(connection, id, seller_id)
    check_version(row, expected)
    refuse_hold(connection, id)
    if status == "active":
        if row["status"] not in edit_statuses:
            raise invalid_state("Only a draft or paused listing can be published.")
        images = connection.scalars(sa.select(listing_images.c.status).where(
            listing_images.c.listing_id == id, listing_images.c.status != "removed",
        )).all()
        if not images or "pending" in images:
            raise invalid_state("Publish with one to four ready photos and no pending uploads.")
    elif row["status"] != "active":
        raise invalid_state("Only an active listing can be paused.")
    change_listing(connection, id, status=status)
    return one_listing(connection, id)


def require_moderator(member: Account):
    if not member.is_moderator:
        raise ApiError(403, "FORBIDDEN", "Moderator access is required.")


def hide_listing(connection: Connection, id: UUID, moderator: Account, reason: str):
    row = lock_listing(connection, id)
    if row["status"] != "moderated":
        # A sold listing is already out of public results, so a late hide is a state conflict.
        if row["status"] not in ("active", "paused"):
            raise invalid_state("Only an active or paused listing can be hidden.")
        change_listing(connection, id, status="moderated")
        connection.execute(audit_events.insert().values(
            id=uuid4(), actor_id=moderator.id, action="listing_hidden",
            target_type="listing", target_id=id, details={"reason": reason},
        ))
        # Keep the hold. Reconciliation releases it only on verified non-payment; payment still sells.
        order_id = held_order_id(connection, id)
        if order_id is not None and request_cancellation(connection, order_id, "moderated"):
            connection.execute(audit_events.insert().values(
                id=uuid4(), actor_id=moderator.id, action="checkout_cancel_requested",
                target_type="order", target_id=order_id, details={"reason": "moderated", "listing_id": str(id)},
            ))
    return one_listing(connection, id)
