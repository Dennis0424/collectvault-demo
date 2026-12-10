import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

metadata = sa.MetaData(schema="collectvault")

listings = sa.Table(
    "listings", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("seller_id", sa.Uuid),
    sa.Column("variant_id", sa.Uuid),
    sa.Column("condition", sa.Text),
    sa.Column("price_minor", sa.BigInteger),
    sa.Column("currency", sa.Text),
    sa.Column("description", sa.Text),
    sa.Column("status", sa.Text),
    sa.Column("version", sa.BigInteger),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)

listing_images = sa.Table(
    "listing_images", metadata,
    sa.Column("listing_id", sa.Uuid, primary_key=True),
    sa.Column("client_upload_id", sa.Uuid, primary_key=True),
    sa.Column("object_key", sa.Text),
    sa.Column("upload_sha256", sa.Text),
    sa.Column("object_sha256", sa.Text),
    sa.Column("status", sa.Text),
    sa.Column("position", sa.SmallInteger),
    sa.Column("lease_token", sa.Uuid),
    sa.Column("lease_until", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True)),
)

listing_upload_discards = sa.Table(
    "listing_upload_discards", metadata,
    sa.Column("listing_id", sa.Uuid, primary_key=True),
    sa.Column("client_upload_id", sa.Uuid, primary_key=True),
)

audit_events = sa.Table(
    "audit_events", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("actor_id", sa.Uuid),
    sa.Column("action", sa.Text),
    sa.Column("target_type", sa.Text),
    sa.Column("target_id", sa.Uuid),
    sa.Column("details", JSONB),
)
