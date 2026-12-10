"""Shared rolling request budgets for the hosted sandbox."""

from datetime import timedelta
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection

from app.errors import rate_limited

WINDOW = timedelta(minutes=1)
GLOBAL_ACTOR = UUID(int=0)
rate_windows = sa.Table(
    "rate_windows", sa.MetaData(schema="collectvault"),
    sa.Column("scope", sa.Text, primary_key=True),
    sa.Column("actor", sa.Uuid, primary_key=True),
    sa.Column("admitted_at", sa.ARRAY(sa.DateTime(timezone=True)), nullable=False),
)


def admit(
    connection: Connection, scope: str, maximum: int, message: str, *, actor: UUID = GLOBAL_ACTOR, count: int = 1,
) -> None:
    if count > maximum:
        raise rate_limited(message, WINDOW.total_seconds())
    connection.execute(
        insert(rate_windows).values(scope=scope, actor=actor, admitted_at=[]).on_conflict_do_nothing()
    )
    bucket = (rate_windows.c.scope == scope, rate_windows.c.actor == actor)
    admitted = connection.execute(
        sa.select(rate_windows.c.admitted_at).where(*bucket).with_for_update()
    ).scalar_one()
    now = connection.scalar(sa.select(sa.func.clock_timestamp()))
    active = sorted(stamp for stamp in admitted if stamp + WINDOW > now)
    excess = len(active) + count - maximum
    if excess > 0:
        raise rate_limited(message, (active[excess - 1] + WINDOW - now).total_seconds())
    connection.execute(rate_windows.update().where(*bucket).values(admitted_at=active + [now] * count))
