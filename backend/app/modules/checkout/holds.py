"""Hold lookups and cancellation requests shared by checkout routes and moderation.

Callers hold the listing lock first. These helpers then lock the order and wake its job, in that order.
"""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.modules.checkout.tables import orders, payment_attempts, reservations
from app.modules.payments.jobs import wake


def held_order_id(connection: Connection, listing_id: UUID) -> UUID | None:
    return connection.scalar(sa.select(reservations.c.order_id).where(
        reservations.c.listing_id == listing_id, reservations.c.status == "held",
    ))


def request_cancellation(connection: Connection, order_id: UUID, reason: str) -> bool:
    """Record the first cancellation request on a pending order and wake its reconciliation job."""
    order = connection.execute(
        sa.select(orders.c.status, orders.c.cancel_requested_at).where(orders.c.id == order_id).with_for_update()
    ).one()
    if order.status != "pending_payment" or order.cancel_requested_at is not None:
        return False
    connection.execute(orders.update().where(orders.c.id == order_id).values(
        cancel_requested_at=sa.func.clock_timestamp(), cancel_request_reason=reason, updated_at=sa.func.now(),
    ))
    wake(connection, connection.scalar(sa.select(payment_attempts.c.id).where(payment_attempts.c.order_id == order_id)))
    return True
