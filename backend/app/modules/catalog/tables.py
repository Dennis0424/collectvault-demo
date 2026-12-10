import sqlalchemy as sa


metadata = sa.MetaData(schema="collectvault")
card_sets = sa.Table(
    "card_sets", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("source_key", sa.Text),
    sa.Column("name", sa.Text),
    sa.Column("released_on", sa.Date),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)
catalog_items = sa.Table(
    "catalog_items", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("set_id", sa.Uuid, sa.ForeignKey(card_sets.c.id)),
    sa.Column("collector_number", sa.String(32)),
    sa.Column("name", sa.Text),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)
item_variants = sa.Table(
    "item_variants", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("catalog_item_id", sa.Uuid, sa.ForeignKey(catalog_items.c.id)),
    sa.Column("language", sa.Text),
    sa.Column("finish", sa.Text),
    sa.Column("rarity", sa.Text),
    sa.Column("image_url", sa.Text),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)
price_points = sa.Table(
    "price_points", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("variant_id", sa.Uuid, sa.ForeignKey(item_variants.c.id)),
    sa.Column("condition", sa.Text),
    sa.Column("currency", sa.Text),
    sa.Column("source", sa.Text),
    sa.Column("observed_on", sa.Date),
    sa.Column("amount_minor", sa.BigInteger),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)
