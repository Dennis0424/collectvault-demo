"""Quote, reserve, order reads and lists, buyer cancellation and shipment for the HTTP API. No provider calls here."""

import hashlib
import json
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, Engine, RowMapping
from sqlalchemy.exc import IntegrityError

from app.errors import ApiError, unavailable
from app.integrations.stripe_gateway import STRIPE_API_VERSION
from app.modules.checkout.holds import request_cancellation
from app.modules.checkout.models import (
    CheckoutView, CreateParams, ItemSnapshot, OrderDetail, OrderSummary, Quote, ReserveRequest, Totals,
)
from app.modules.checkout.tables import checkout_jobs, idempotency_keys, orders, payment_attempts, reservations
from app.modules.marketplace.listings import invalid_state, listing_query, lock_listing, not_found
from app.modules.marketplace.tables import listings
from app.paging import CursorCodec, Page, PageInput
from app.rate_limits import admit

CREATE_WINDOW = timedelta(minutes=10)
SESSION_LIFETIME = timedelta(minutes=45)
HIDDEN_STATUSES = ("draft", "paused", "moderated")


def listing_unavailable() -> ApiError:
    return ApiError(409, "LISTING_UNAVAILABLE", "This card is no longer available. Refresh the results.")


def quote_changed() -> ApiError:
    return ApiError(409, "QUOTE_CHANGED", "Review the updated quote before paying.")


def require_purchasable(row: RowMapping | None, buyer_id: UUID):
    if row is None or row["status"] in HIDDEN_STATUSES:
        raise not_found()
    if row["seller_id"] == buyer_id:
        raise ApiError(403, "SELF_PURCHASE", "You can't buy your own listing.")
    if row["status"] != "active" or row["held"]:
        raise listing_unavailable()


def item_snapshot(row: RowMapping) -> ItemSnapshot:
    return ItemSnapshot(
        variant_id=row["variant_id"], set_name=row["set_name"], card_name=row["card_name"],
        collector_number=row["collector_number"], language=row["language"], finish=row["finish"],
        condition=row["condition"],
    )


def quote_for(row: RowMapping) -> Quote:
    return Quote(
        listing_id=row["id"], listing_version=row["version"], item=item_snapshot(row),
        totals=Totals.for_price(row["price_minor"]),
    )


def get_quote(db: Engine, listing_id: UUID, buyer_id: UUID) -> Quote:
    with db.connect() as connection:
        row = connection.execute(listing_query.where(listings.c.id == listing_id)).mappings().one_or_none()
    require_purchasable(row, buyer_id)
    return quote_for(row)


def request_digest(body: ReserveRequest) -> str:
    """Hash the canonical validated body, including the normalized address and the confirmed quote."""
    canonical = {"operation": "POST /checkout", "body": body.model_dump(mode="json")}
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def create_params(
    order_id: UUID, attempt_id: UUID, item: ItemSnapshot, totals: Totals, expires_at: int, web_origin: str,
) -> CreateParams:
    """Freeze the exact Checkout Session request so every retry sends byte-identical parameters."""
    return_url = f"{web_origin.rstrip('/')}/orders/{order_id}"
    name = f"{item.card_name} - {item.set_name} {item.collector_number} ({item.finish}, {item.condition})"
    form = [
        ("mode", "payment"),
        ("client_reference_id", str(order_id)),
        ("metadata[order_id]", str(order_id)),
        ("metadata[attempt_id]", str(attempt_id)),
        ("payment_method_types[0]", "card"),
        ("payment_intent_data[capture_method]", "automatic"),
        ("payment_intent_data[metadata][order_id]", str(order_id)),
        ("payment_intent_data[metadata][attempt_id]", str(attempt_id)),
        ("line_items[0][quantity]", "1"),
        ("line_items[0][price_data][currency]", "myr"),
        ("line_items[0][price_data][unit_amount]", str(totals.subtotal_minor)),
        ("line_items[0][price_data][product_data][name]", name[:250]),
        ("line_items[1][quantity]", "1"),
        ("line_items[1][price_data][currency]", "myr"),
        ("line_items[1][price_data][unit_amount]", str(totals.shipping_minor)),
        ("line_items[1][price_data][product_data][name]", "Simulated shipping"),
        ("allow_promotion_codes", "false"),
        ("automatic_tax[enabled]", "false"),
        ("adaptive_pricing[enabled]", "false"),
        ("after_expiration[recovery][enabled]", "false"),
        ("expires_at", str(expires_at)),
        ("success_url", return_url),
        ("cancel_url", return_url),
    ]
    return CreateParams(
        version=1, api_version=STRIPE_API_VERSION, form=form, expires_at=expires_at,
        amount_total=totals.total_minor, currency="myr",
    )


def _summary_fields(row: RowMapping) -> dict:
    confirmed = row["status"] == "confirmed"
    return {
        "id": row["id"], "listing_id": row["listing_id"], "status": row["status"],
        "item": ItemSnapshot.model_validate(row["item_snapshot"]),
        "totals": Totals(
            currency="MYR", subtotal_minor=row["subtotal_minor"], shipping_minor=row["shipping_minor"],
            tax_minor=row["tax_minor"], total_minor=row["total_minor"],
        ),
        "fulfilment_status": ("shipped" if row["shipped_at"] else "unshipped") if confirmed else None,
        "closed_reason": row["closed_reason"], "created_at": row["created_at"],
    }


def order_summary(row: RowMapping) -> OrderSummary:
    return OrderSummary(**_summary_fields(row))


def order_detail(row: RowMapping) -> OrderDetail:
    return OrderDetail(
        **_summary_fields(row), shipping_address=row["shipping_address"], confirmed_at=row["confirmed_at"],
        shipped_at=row["shipped_at"], tracking_reference=row["tracking_reference"],
        cancel_requested=row["cancel_requested_at"] is not None,
    )


def _order(connection: Connection, order_id: UUID) -> RowMapping:
    return connection.execute(sa.select(orders).where(orders.c.id == order_id)).mappings().one()


def reserve(
    db: Engine, buyer_id: UUID, key: UUID, body: ReserveRequest, *, accepting: bool, web_origin: str,
    hosted_sandbox: bool = False,
) -> tuple[int, OrderSummary]:
    digest = request_digest(body)
    order_id = uuid4()
    key_match = (idempotency_keys.c.buyer_id == buyer_id, idempotency_keys.c.key == key)
    if hosted_sandbox and accepting:
        # Keep the submission charge even when validation rolls back the reservation transaction.
        with db.begin() as connection:
            if not connection.scalar(sa.select(sa.exists().where(*key_match))):
                admit(connection, "checkout_submit", 30, "Too many checkout requests. Wait before trying again.",
                      actor=buyer_id)
    try:
        with db.begin() as connection:
            # Claim the scoped key first. A concurrent claim waits here for the other transaction to finish.
            claimed = connection.execute(
                insert(idempotency_keys)
                .values(buyer_id=buyer_id, key=key, request_sha256=digest, order_id=order_id)
                .on_conflict_do_nothing(index_elements=[idempotency_keys.c.buyer_id, idempotency_keys.c.key])
                .returning(idempotency_keys.c.order_id)
            ).scalar_one_or_none()
            if claimed is None:
                existing = connection.execute(sa.select(idempotency_keys).where(*key_match)).mappings().one()
                if existing["request_sha256"] != digest:
                    raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "Resolve the original checkout request first.")
                # A committed replay resolves before any listing or initiation-flag check.
                return 200, order_summary(_order(connection, existing["order_id"]))
            if not accepting:
                raise unavailable()
            if hosted_sandbox:
                admit(connection, "checkout_reserve", 6, "Too many new checkouts. Wait before trying again.",
                      actor=buyer_id)

            lock_listing(connection, body.listing_id)
            row = connection.execute(listing_query.where(listings.c.id == body.listing_id)).mappings().one()
            require_purchasable(row, buyer_id)
            quote = quote_for(row)
            if (
                quote.listing_version != body.expected_listing_version
                or quote.totals.total_minor != body.expected_total_minor
            ):
                raise quote_changed()

            started = connection.scalar(sa.select(sa.func.date_trunc("second", sa.func.clock_timestamp())))
            expires_at = started + SESSION_LIFETIME
            attempt_id = uuid4()
            params = create_params(
                order_id, attempt_id, quote.item, quote.totals, int(expires_at.timestamp()), web_origin,
            )
            connection.execute(orders.insert().values(
                id=order_id, listing_id=row["id"], variant_id=row["variant_id"], buyer_id=buyer_id,
                seller_id=row["seller_id"], item_snapshot=quote.item.model_dump(mode="json"), currency="MYR",
                subtotal_minor=quote.totals.subtotal_minor, shipping_minor=quote.totals.shipping_minor,
                tax_minor=quote.totals.tax_minor, total_minor=quote.totals.total_minor,
                shipping_address=body.shipping_address.model_dump(mode="json"),
            ))
            connection.execute(reservations.insert().values(
                order_id=order_id, listing_id=row["id"], provider_expires_at=expires_at,
            ))
            connection.execute(payment_attempts.insert().values(
                id=attempt_id, order_id=order_id, create_until=started + CREATE_WINDOW,
                stripe_create_key=f"collectvault-checkout-{attempt_id}",
                stripe_create_params=params.model_dump(mode="json"),
            ))
            connection.execute(checkout_jobs.insert().values(attempt_id=attempt_id, run_after=sa.func.clock_timestamp()))
            connection.execute(listings.update().where(listings.c.id == row["id"]).values(
                version=listings.c.version + 1, updated_at=sa.func.now(),
            ))
            return 202, order_summary(_order(connection, order_id))
    except IntegrityError as error:
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if constraint == "ix_reservation_one_hold":
            raise listing_unavailable() from None
        raise


def get_order(db: Engine, order_id: UUID, member_id: UUID) -> OrderDetail:
    with db.connect() as connection:
        row = connection.execute(sa.select(orders).where(
            orders.c.id == order_id,
            sa.or_(
                orders.c.buyer_id == member_id,
                sa.and_(orders.c.seller_id == member_id, orders.c.status == "confirmed"),
            ),
        )).mappings().one_or_none()
    if row is None:
        raise not_found()
    return order_detail(row)


# Lists never select the shipping address.
summary_columns = (
    orders.c.id, orders.c.listing_id, orders.c.status, orders.c.item_snapshot, orders.c.subtotal_minor,
    orders.c.shipping_minor, orders.c.tax_minor, orders.c.total_minor, orders.c.shipped_at, orders.c.closed_reason,
    orders.c.created_at,
)


def order_page(db: Engine, codec: CursorCodec, page: PageInput, scope: list[str], *filters) -> Page[OrderSummary]:
    """Newest first by created time then ID, with a keyset cursor bound to the list and the caller."""
    query = sa.select(*summary_columns).where(*filters)
    if page.cursor is not None:
        raw_time, row_id = codec.decode(page.cursor, scope)
        try:
            created = datetime.fromisoformat(raw_time)
        except ValueError:
            raise ApiError(400, "INVALID_CURSOR", "Restart pagination.") from None
        query = query.where(sa.tuple_(orders.c.created_at, orders.c.id) < sa.tuple_(created, row_id))
    with db.connect() as connection:
        rows = connection.execute(
            query.order_by(orders.c.created_at.desc(), orders.c.id.desc()).limit(page.limit + 1)
        ).mappings().all()
    items = [order_summary(row) for row in rows[:page.limit]]
    last = rows[page.limit - 1] if len(rows) > page.limit else None
    return Page(items=items, next_cursor=codec.encode(scope, last["created_at"], last["id"]) if last else None)


def purchases(db: Engine, codec: CursorCodec, page: PageInput, buyer_id: UUID) -> Page[OrderSummary]:
    """Every order the caller bought, in any state."""
    return order_page(db, codec, page, ["orders", "newest", str(buyer_id)], orders.c.buyer_id == buyer_id)


def sales(db: Engine, codec: CursorCodec, page: PageInput, seller_id: UUID) -> Page[OrderSummary]:
    """Confirmed orders only: a seller's view of an order begins at confirmation."""
    return order_page(
        db, codec, page, ["seller_orders", "newest", str(seller_id)],
        orders.c.seller_id == seller_id, orders.c.status == "confirmed",
    )


def ship_order(db: Engine, order_id: UUID, member_id: UUID, reference: str | None) -> OrderDetail:
    """Mark a confirmed order shipped once, under the listing then order locks.

    The same normalized reference again returns the current detail without a write. A different one conflicts.
    The buyer gets 403. Anyone else, and the seller before confirmation, gets 404 and no order detail.
    """
    with db.begin() as connection:
        parties = connection.execute(
            sa.select(orders.c.listing_id, orders.c.seller_id).where(
                orders.c.id == order_id, sa.or_(orders.c.buyer_id == member_id, orders.c.seller_id == member_id),
            )
        ).one_or_none()
        if parties is None:
            raise not_found()
        if parties.seller_id != member_id:
            raise ApiError(403, "FORBIDDEN", "Only the seller can mark this order shipped.")
        connection.execute(sa.select(listings.c.id).where(listings.c.id == parties.listing_id).with_for_update())
        order = connection.execute(
            sa.select(orders).where(orders.c.id == order_id).with_for_update()
        ).mappings().one()
        if order["status"] != "confirmed":
            raise not_found()
        if order["shipped_at"] is None:
            connection.execute(orders.update().where(orders.c.id == order_id).values(
                shipped_at=sa.func.clock_timestamp(), tracking_reference=reference, updated_at=sa.func.now(),
            ))
            return order_detail(_order(connection, order_id))
        if order["tracking_reference"] != reference:
            raise invalid_state("This order is already marked shipped with different tracking details.")
        return order_detail(order)


def checkout_view(db: Engine, order_id: UUID, buyer_id: UUID) -> CheckoutView:
    with db.connect() as connection:
        row = connection.execute(
            sa.select(
                orders.c.status, orders.c.cancel_requested_at, payment_attempts.c.state,
                payment_attempts.c.stripe_session_id, payment_attempts.c.checkout_url,
                payment_attempts.c.review_code, reservations.c.provider_expires_at,
                sa.func.clock_timestamp().label("now"),
            )
            .select_from(
                orders.join(payment_attempts, payment_attempts.c.order_id == orders.c.id)
                .join(reservations, reservations.c.order_id == orders.c.id)
            )
            .where(orders.c.id == order_id, orders.c.buyer_id == buyer_id)
        ).mappings().one_or_none()
    if row is None:
        raise not_found()
    pending = row["status"] == "pending_payment"
    bound = row["stripe_session_id"] is not None
    elapsed = bound and row["now"] >= row["provider_expires_at"]
    if not pending:
        state = "closed"
    elif row["review_code"] is not None:
        state = "review"
    elif row["cancel_requested_at"] is not None or elapsed:
        state = "closing"
    elif bound and row["state"] == "open" and row["checkout_url"]:
        state = "ready"
    else:
        state = "preparing"
    return CheckoutView(
        order_id=order_id, order_status=row["status"], state=state,
        checkout_url=row["checkout_url"] if state == "ready" else None,
        expires_at=row["provider_expires_at"] if pending and bound else None,
    )


def cancel_order(db: Engine, order_id: UUID, buyer_id: UUID) -> tuple[int, OrderDetail]:
    with db.begin() as connection:
        listing_id = connection.scalar(sa.select(orders.c.listing_id).where(
            orders.c.id == order_id, orders.c.buyer_id == buyer_id,
        ))
        if listing_id is None:
            raise not_found()
        lock_listing(connection, listing_id)
        status = connection.scalar(sa.select(orders.c.status).where(orders.c.id == order_id).with_for_update())
        if status == "confirmed":
            raise invalid_state("This order is already paid.")
        if status == "cancelled":
            return 200, order_detail(_order(connection, order_id))
        request_cancellation(connection, order_id, "buyer_cancelled")
        return 202, order_detail(_order(connection, order_id))
