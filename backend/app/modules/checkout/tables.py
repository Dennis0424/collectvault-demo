import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.modules.marketplace.tables import metadata

orders = sa.Table(
    "orders", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("listing_id", sa.Uuid),
    sa.Column("variant_id", sa.Uuid),
    sa.Column("buyer_id", sa.Uuid),
    sa.Column("seller_id", sa.Uuid),
    sa.Column("item_snapshot", JSONB),
    sa.Column("currency", sa.Text),
    sa.Column("subtotal_minor", sa.BigInteger),
    sa.Column("shipping_minor", sa.BigInteger),
    sa.Column("tax_minor", sa.BigInteger),
    sa.Column("total_minor", sa.BigInteger),
    sa.Column("shipping_address", JSONB),
    sa.Column("status", sa.Text),
    sa.Column("cancel_requested_at", sa.DateTime(timezone=True)),
    sa.Column("cancel_request_reason", sa.Text),
    sa.Column("closed_reason", sa.Text),
    sa.Column("confirmed_at", sa.DateTime(timezone=True)),
    sa.Column("shipped_at", sa.DateTime(timezone=True)),
    sa.Column("tracking_reference", sa.Text),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)

reservations = sa.Table(
    "reservations", metadata,
    sa.Column("order_id", sa.Uuid, primary_key=True),
    sa.Column("listing_id", sa.Uuid),
    sa.Column("status", sa.Text),
    sa.Column("provider_expires_at", sa.DateTime(timezone=True)),
    sa.Column("closed_at", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)

payment_attempts = sa.Table(
    "payment_attempts", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("order_id", sa.Uuid),
    sa.Column("state", sa.Text),
    sa.Column("create_until", sa.DateTime(timezone=True)),
    sa.Column("stripe_create_key", sa.Text),
    sa.Column("stripe_create_params", JSONB),
    sa.Column("creation_started_at", sa.DateTime(timezone=True)),
    sa.Column("stripe_session_id", sa.Text),
    sa.Column("stripe_payment_intent_id", sa.Text),
    sa.Column("checkout_url", sa.Text),
    sa.Column("review_code", sa.Text),
    sa.Column("last_checked_at", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)

idempotency_keys = sa.Table(
    "idempotency_keys", metadata,
    sa.Column("buyer_id", sa.Uuid, primary_key=True),
    sa.Column("key", sa.Uuid, primary_key=True),
    sa.Column("request_sha256", sa.Text),
    sa.Column("order_id", sa.Uuid),
    sa.Column("created_at", sa.DateTime(timezone=True)),
)

stripe_events = sa.Table(
    "stripe_events", metadata,
    sa.Column("event_id", sa.Text, primary_key=True),
    sa.Column("type", sa.Text),
    sa.Column("session_id", sa.Text),
    sa.Column("attempt_id", sa.Uuid),
    sa.Column("received_at", sa.DateTime(timezone=True)),
)

checkout_jobs = sa.Table(
    "checkout_jobs", metadata,
    sa.Column("attempt_id", sa.Uuid, primary_key=True),
    sa.Column("run_after", sa.DateTime(timezone=True)),
    sa.Column("wake_version", sa.BigInteger),
    sa.Column("lease_token", sa.Uuid),
    sa.Column("lease_until", sa.DateTime(timezone=True)),
    sa.Column("failure_count", sa.Integer),
    sa.Column("last_error_code", sa.Text),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)


def listing_is_held(listing_id):
    """True while a pending order holds the listing. Uses the partial unique held-reservation index."""
    return sa.exists().where(reservations.c.listing_id == listing_id, reservations.c.status == "held")
