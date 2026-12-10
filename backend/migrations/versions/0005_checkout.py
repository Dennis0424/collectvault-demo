"""Add checkout: orders, holds, payment attempts, idempotency keys, the Stripe inbox and checkout jobs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_checkout"
down_revision = "0004_upload_discards"
branch_labels = None
depends_on = None

SCHEMA = "collectvault"
TABLES = ("orders", "reservations", "payment_attempts", "idempotency_keys", "stripe_events", "checkout_jobs")
CODE = "'^[a-z][a-z_]{0,63}$'"


def foreign_id(name, table, *, nullable=False, column="id"):
    return sa.Column(
        name, sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.{table}.{column}", ondelete="RESTRICT"), nullable=nullable,
    )


def timestamp(name, *, nullable=False):
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=nullable,
        server_default=None if nullable else sa.func.now(),
    )


def check(name, condition):
    return sa.CheckConstraint(condition, name=name)


# Allowed state changes. Terminal rows never move again and provider identifiers bind once.
GUARDS = {
    "orders": """
        IF NEW.status IS DISTINCT FROM OLD.status AND OLD.status <> 'pending_payment' THEN
            RAISE EXCEPTION 'A terminal order status is final.' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.cancel_requested_at IS NOT NULL AND (
            NEW.cancel_requested_at IS DISTINCT FROM OLD.cancel_requested_at
            OR NEW.cancel_request_reason IS DISTINCT FROM OLD.cancel_request_reason
        ) THEN
            RAISE EXCEPTION 'The first cancellation request is kept.' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.confirmed_at IS NOT NULL AND NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at THEN
            RAISE EXCEPTION 'Confirmation time is final.' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.shipped_at IS NOT NULL AND (
            NEW.shipped_at IS DISTINCT FROM OLD.shipped_at
            OR NEW.tracking_reference IS DISTINCT FROM OLD.tracking_reference
        ) THEN
            RAISE EXCEPTION 'Shipment details are final.' USING ERRCODE = 'check_violation';
        END IF;
    """,
    "reservations": """
        IF NEW.status IS DISTINCT FROM OLD.status AND OLD.status <> 'held' THEN
            RAISE EXCEPTION 'A closed hold is final.' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.closed_at IS NOT NULL AND NEW.closed_at IS DISTINCT FROM OLD.closed_at THEN
            RAISE EXCEPTION 'Hold closing time is final.' USING ERRCODE = 'check_violation';
        END IF;
    """,
    "payment_attempts": """
        IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
            (OLD.state = 'unstarted' AND NEW.state IN ('creating', 'closed_unpaid'))
            OR (OLD.state = 'creating' AND NEW.state IN ('open', 'captured', 'closed_unpaid'))
            OR (OLD.state = 'open' AND NEW.state IN ('captured', 'closed_unpaid'))
        ) THEN
            RAISE EXCEPTION 'This payment attempt transition is not allowed.' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.creation_started_at IS NOT NULL AND NEW.creation_started_at IS DISTINCT FROM OLD.creation_started_at THEN
            RAISE EXCEPTION 'The creation marker is final.' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.stripe_session_id IS NOT NULL AND NEW.stripe_session_id IS DISTINCT FROM OLD.stripe_session_id THEN
            RAISE EXCEPTION 'A bound Checkout Session is final.' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.stripe_payment_intent_id IS NOT NULL
            AND NEW.stripe_payment_intent_id IS DISTINCT FROM OLD.stripe_payment_intent_id THEN
            RAISE EXCEPTION 'A bound PaymentIntent is final.' USING ERRCODE = 'check_violation';
        END IF;
    """,
}


def upgrade():
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        foreign_id("listing_id", "listings"),
        foreign_id("variant_id", "item_variants"),
        foreign_id("buyer_id", "users"),
        foreign_id("seller_id", "users"),
        sa.Column("item_snapshot", JSONB(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("subtotal_minor", sa.BigInteger(), nullable=False),
        sa.Column("shipping_minor", sa.BigInteger(), nullable=False),
        sa.Column("tax_minor", sa.BigInteger(), nullable=False),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("shipping_address", JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending_payment"),
        timestamp("cancel_requested_at", nullable=True),
        sa.Column("cancel_request_reason", sa.Text()),
        sa.Column("closed_reason", sa.Text()),
        timestamp("confirmed_at", nullable=True),
        timestamp("shipped_at", nullable=True),
        sa.Column("tracking_reference", sa.Text()),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.UniqueConstraint("id", "listing_id", name="order_listing_identity"),
        check("order_parties", "buyer_id <> seller_id"),
        check("order_currency", "currency = 'MYR'"),
        check(
            "order_amounts",
            "subtotal_minor BETWEEN 200 AND 100000000 AND shipping_minor = 800 AND tax_minor = 0 "
            "AND total_minor = subtotal_minor + shipping_minor + tax_minor",
        ),
        check("order_status", "status IN ('pending_payment', 'confirmed', 'cancelled')"),
        check(
            "order_cancel_request",
            "(cancel_requested_at IS NULL) = (cancel_request_reason IS NULL) "
            "AND (cancel_request_reason IS NULL OR cancel_request_reason IN ('buyer_cancelled', 'moderated'))",
        ),
        check(
            "order_closed_reason",
            "(closed_reason IS NOT NULL) = (status = 'cancelled') AND (closed_reason IS NULL OR "
            "closed_reason IN ('buyer_cancelled', 'moderated', 'expired', 'setup_timeout'))",
        ),
        check("order_confirmed_at", "(confirmed_at IS NOT NULL) = (status = 'confirmed')"),
        check(
            "order_shipment",
            "(shipped_at IS NULL OR status = 'confirmed') AND (tracking_reference IS NULL OR "
            "(shipped_at IS NOT NULL AND char_length(tracking_reference) BETWEEN 1 AND 80))",
        ),
        check(
            "order_item_snapshot",
            "jsonb_typeof(item_snapshot) = 'object' AND item_snapshot ?& ARRAY['variant_id', 'set_name', "
            "'card_name', 'collector_number', 'language', 'finish', 'condition'] "
            "AND item_snapshot->>'variant_id' = variant_id::text AND item_snapshot->>'language' = 'en' "
            "AND item_snapshot->>'condition' IN ('NM', 'LP', 'MP', 'HP', 'DMG')",
        ),
        check(
            "order_shipping_address",
            "jsonb_typeof(shipping_address) = 'object' AND shipping_address ?& ARRAY['recipient_name', 'line1', "
            "'line2', 'city', 'state', 'postal_code', 'country'] AND shipping_address->>'country' = 'MY' "
            "AND shipping_address->>'postal_code' ~ '^[0-9]{5}$'",
        ),
        schema=SCHEMA,
    )
    op.create_table(
        "reservations",
        sa.Column("order_id", sa.Uuid(), primary_key=True),
        foreign_id("listing_id", "listings"),
        sa.Column("status", sa.Text(), nullable=False, server_default="held"),
        sa.Column("provider_expires_at", sa.DateTime(timezone=True), nullable=False),
        timestamp("closed_at", nullable=True),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.ForeignKeyConstraint(
            ["order_id", "listing_id"], [f"{SCHEMA}.orders.id", f"{SCHEMA}.orders.listing_id"],
            name="reservation_order_listing", ondelete="RESTRICT",
        ),
        check("reservation_status", "status IN ('held', 'consumed', 'released')"),
        check("reservation_closed_at", "(closed_at IS NULL) = (status = 'held')"),
        check("reservation_whole_second_expiry", "provider_expires_at = date_trunc('second', provider_expires_at)"),
        schema=SCHEMA,
    )
    op.create_table(
        "payment_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "order_id", sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.orders.id", ondelete="RESTRICT"),
            nullable=False, unique=True,
        ),
        sa.Column("state", sa.Text(), nullable=False, server_default="unstarted"),
        sa.Column("create_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stripe_create_key", sa.Text(), nullable=False, unique=True),
        sa.Column("stripe_create_params", JSONB(), nullable=False),
        timestamp("creation_started_at", nullable=True),
        sa.Column("stripe_session_id", sa.Text(), unique=True),
        sa.Column("stripe_payment_intent_id", sa.Text(), unique=True),
        sa.Column("checkout_url", sa.Text()),
        sa.Column("review_code", sa.Text()),
        timestamp("last_checked_at", nullable=True),
        timestamp("created_at"),
        timestamp("updated_at"),
        check("attempt_state", "state IN ('unstarted', 'creating', 'open', 'captured', 'closed_unpaid')"),
        check("attempt_create_key", "stripe_create_key = 'collectvault-checkout-' || id::text"),
        check("attempt_create_params", "jsonb_typeof(stripe_create_params) = 'object'"),
        check("attempt_unstarted", "state <> 'unstarted' OR (creation_started_at IS NULL AND stripe_session_id IS NULL)"),
        check("attempt_creating", "state <> 'creating' OR creation_started_at IS NOT NULL"),
        check("attempt_session_bound", "state NOT IN ('open', 'captured') OR stripe_session_id IS NOT NULL"),
        check("attempt_captured", "state <> 'captured' OR stripe_payment_intent_id IS NOT NULL"),
        check("attempt_session_started", "stripe_session_id IS NULL OR creation_started_at IS NOT NULL"),
        check("attempt_intent_session", "stripe_payment_intent_id IS NULL OR stripe_session_id IS NOT NULL"),
        check("attempt_session_format", "stripe_session_id ~ '^cs_test_[A-Za-z0-9_]{1,250}$'"),
        check("attempt_intent_format", "stripe_payment_intent_id ~ '^pi_[A-Za-z0-9_]{1,250}$'"),
        check(
            "attempt_checkout_url",
            "checkout_url IS NULL OR (state = 'open' AND checkout_url ~ '^https://' AND char_length(checkout_url) <= 2048)",
        ),
        check("attempt_review_code", f"review_code ~ {CODE}"),
        schema=SCHEMA,
    )
    op.create_table(
        "idempotency_keys",
        foreign_id("buyer_id", "users"),
        sa.Column("key", sa.Uuid(), nullable=False),
        sa.Column("request_sha256", sa.String(64), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False, unique=True),
        timestamp("created_at"),
        sa.PrimaryKeyConstraint("buyer_id", "key"),
        # The preallocated order ID is claimed before the order row exists in the same transaction.
        sa.ForeignKeyConstraint(
            ["order_id"], [f"{SCHEMA}.orders.id"], name="idempotency_key_order",
            ondelete="RESTRICT", deferrable=True, initially="DEFERRED",
        ),
        check("idempotency_request_sha256", "request_sha256 ~ '^[0-9a-f]{64}$'"),
        schema=SCHEMA,
    )
    op.create_table(
        "stripe_events",
        sa.Column("event_id", sa.Text(), primary_key=True),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        foreign_id("attempt_id", "payment_attempts", nullable=True),
        timestamp("received_at"),
        check("stripe_event_id", "event_id ~ '^evt_[A-Za-z0-9_]{1,250}$'"),
        check("stripe_event_type", "type IN ('checkout.session.completed', 'checkout.session.expired')"),
        check("stripe_event_session", "session_id ~ '^cs_test_[A-Za-z0-9_]{1,250}$'"),
        schema=SCHEMA,
    )
    op.create_table(
        "checkout_jobs",
        sa.Column(
            "attempt_id", sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.payment_attempts.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        timestamp("run_after", nullable=True),
        sa.Column("wake_version", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Uuid()),
        timestamp("lease_until", nullable=True),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error_code", sa.Text()),
        timestamp("created_at"),
        timestamp("updated_at"),
        check("checkout_job_wake_version", "wake_version >= 0"),
        check("checkout_job_failures", "failure_count >= 0"),
        check("checkout_job_lease", "(lease_token IS NULL) = (lease_until IS NULL)"),
        check("checkout_job_error_code", f"last_error_code ~ {CODE}"),
        schema=SCHEMA,
    )

    for name, table, columns, options in (
        ("ix_order_one_confirmed_listing", "orders", ["listing_id"],
         {"unique": True, "postgresql_where": sa.text("status = 'confirmed'")}),
        ("ix_order_listing", "orders", ["listing_id"], {}),
        ("ix_order_variant", "orders", ["variant_id"], {}),
        ("ix_order_seller", "orders", ["seller_id"], {}),
        ("ix_order_buyer_newest", "orders", ["buyer_id", sa.text("created_at DESC"), sa.text("id DESC")], {}),
        ("ix_order_seller_confirmed_newest", "orders", ["seller_id", sa.text("created_at DESC"), sa.text("id DESC")],
         {"postgresql_where": sa.text("status = 'confirmed'")}),
        ("ix_reservation_one_hold", "reservations", ["listing_id"],
         {"unique": True, "postgresql_where": sa.text("status = 'held'")}),
        ("ix_reservation_listing", "reservations", ["listing_id"], {}),
        ("ix_reservation_open_expiry", "reservations", ["provider_expires_at", "order_id"],
         {"postgresql_where": sa.text("status = 'held'")}),
        ("ix_attempt_review", "payment_attempts", ["review_code", "id"],
         {"postgresql_where": sa.text("review_code IS NOT NULL")}),
        ("ix_stripe_event_attempt", "stripe_events", ["attempt_id"], {}),
        ("ix_stripe_event_session", "stripe_events", ["session_id"], {}),
        ("ix_stripe_event_unresolved", "stripe_events", ["received_at", "event_id"],
         {"postgresql_where": sa.text("attempt_id IS NULL")}),
        ("ix_checkout_job_due", "checkout_jobs", ["run_after", "attempt_id"],
         {"postgresql_where": sa.text("run_after IS NOT NULL")}),
    ):
        op.create_index(name, table, columns, schema=SCHEMA, **options)

    for table, body in GUARDS.items():
        function = f"{SCHEMA}.guard_{table}_transition"
        op.execute(
            f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql "
            f"SET search_path = pg_catalog AS $guard$ BEGIN {body} RETURN NEW; END $guard$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION {function}() FROM PUBLIC")
        op.execute(
            f"CREATE TRIGGER {table}_transition_guard BEFORE UPDATE ON {SCHEMA}.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )

    private = ", ".join(f"{SCHEMA}.{name}" for name in TABLES)
    op.execute(f"REVOKE ALL ON {private} FROM PUBLIC")
    browser_roles = op.get_bind().execute(
        sa.text("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
    ).scalars()
    for role in browser_roles:
        op.execute(f"REVOKE ALL ON {private} FROM {role}")
    op.execute(f"GRANT SELECT ON {private} TO collectvault_api")
    # Snapshots, amounts, provider inputs and keys are insert-only for the runtime login.
    for table, inserted, updated in (
        ("orders",
         "id, listing_id, variant_id, buyer_id, seller_id, item_snapshot, currency, subtotal_minor, "
         "shipping_minor, tax_minor, total_minor, shipping_address",
         "status, cancel_requested_at, cancel_request_reason, closed_reason, confirmed_at, shipped_at, "
         "tracking_reference, updated_at"),
        ("reservations", "order_id, listing_id, provider_expires_at", "status, closed_at, updated_at"),
        ("payment_attempts", "id, order_id, create_until, stripe_create_key, stripe_create_params",
         "state, creation_started_at, stripe_session_id, stripe_payment_intent_id, checkout_url, review_code, "
         "last_checked_at, updated_at"),
        ("idempotency_keys", "buyer_id, key, request_sha256, order_id", None),
        ("stripe_events", "event_id, type, session_id, attempt_id", None),
        ("checkout_jobs", "attempt_id, run_after",
         "run_after, wake_version, lease_token, lease_until, failure_count, last_error_code, updated_at"),
    ):
        op.execute(f"GRANT INSERT ({inserted}) ON {SCHEMA}.{table} TO collectvault_api")
        if updated:
            op.execute(f"GRANT UPDATE ({updated}) ON {SCHEMA}.{table} TO collectvault_api")


def downgrade():
    for table in GUARDS:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_transition_guard ON {SCHEMA}.{table}")
        op.execute(f"DROP FUNCTION IF EXISTS {SCHEMA}.guard_{table}_transition()")
    for table in ("checkout_jobs", "stripe_events", "idempotency_keys", "payment_attempts", "reservations", "orders"):
        op.drop_table(table, schema=SCHEMA)
