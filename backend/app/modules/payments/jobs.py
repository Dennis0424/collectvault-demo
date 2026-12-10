"""Durable checkout job queue: fenced leases, renewal, completion and wakes.

Every function here runs in a job-only transaction or as the last lock of an aggregate transaction.
A lease moves `run_after` to the lease expiry, so a crashed worker's job becomes due again on its own.
A worker leases one job at a time and renews that lease while it works, so the lease cannot lapse under a
live worker. Every write is fenced by the lease token.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.modules.checkout.tables import checkout_jobs

now = sa.func.clock_timestamp


@dataclass(frozen=True)
class Lease:
    attempt_id: UUID
    token: UUID
    wake_version: int


def seconds(value: float):
    return sa.literal_column("interval '1 second'") * sa.literal(float(value), sa.Float)


def lease_due(
    engine: Engine, *, limit: int, lease_seconds: float, exclude: Sequence[UUID] = (),
) -> list[Lease]:
    """Lease up to `limit` due jobs that no live lease holds. `exclude` skips jobs already worked this pass."""
    conditions = [
        checkout_jobs.c.run_after <= now(),
        sa.or_(checkout_jobs.c.lease_until.is_(None), checkout_jobs.c.lease_until <= now()),
    ]
    if exclude:
        conditions.append(checkout_jobs.c.attempt_id.not_in(list(exclude)))
    due = (
        sa.select(checkout_jobs.c.attempt_id)
        .where(*conditions)
        .order_by(checkout_jobs.c.run_after, checkout_jobs.c.attempt_id)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .cte("due")
    )
    lease_until = now() + seconds(lease_seconds)
    statement = (
        checkout_jobs.update()
        .where(checkout_jobs.c.attempt_id == due.c.attempt_id)
        .values(lease_token=sa.func.gen_random_uuid(), lease_until=lease_until, run_after=lease_until, updated_at=now())
        .returning(checkout_jobs.c.attempt_id, checkout_jobs.c.lease_token, checkout_jobs.c.wake_version)
    )
    with engine.begin() as connection:
        rows = connection.execute(statement).all()
    return [Lease(row.attempt_id, row.lease_token, row.wake_version) for row in rows]


def renew(engine: Engine, lease: Lease, *, lease_seconds: float) -> bool:
    """Extend a lease that this worker still holds. False means another worker leased the job since."""
    lease_until = now() + seconds(lease_seconds)
    statement = (
        checkout_jobs.update()
        .where(checkout_jobs.c.attempt_id == lease.attempt_id, checkout_jobs.c.lease_token == lease.token)
        .values(lease_until=lease_until, run_after=lease_until, updated_at=now())
    )
    with engine.begin() as connection:
        connection.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
        return connection.execute(statement).rowcount == 1


def complete(
    engine: Engine, lease: Lease, *, delay: float | None, failed: bool = False, error_code: str | None = None,
) -> bool:
    """Release the lease and schedule the next run. A stale token changes nothing.

    `delay=None` parks the job. A wake that arrived during processing keeps the job due now.
    """
    next_run = sa.null() if delay is None else now() + seconds(max(delay, 0))
    statement = (
        checkout_jobs.update()
        .where(checkout_jobs.c.attempt_id == lease.attempt_id, checkout_jobs.c.lease_token == lease.token)
        .values(
            run_after=sa.case((checkout_jobs.c.wake_version != lease.wake_version, now()), else_=next_run),
            lease_token=None, lease_until=None,
            failure_count=checkout_jobs.c.failure_count + 1 if failed else 0,
            last_error_code=error_code if failed else None,
            updated_at=now(),
        )
    )
    with engine.begin() as connection:
        return connection.execute(statement).rowcount == 1


def wake(connection: Connection, attempt_id: UUID) -> None:
    """Advance the wake version and make the job due now, including a parked or leased job."""
    connection.execute(
        checkout_jobs.update().where(checkout_jobs.c.attempt_id == attempt_id).values(
            wake_version=checkout_jobs.c.wake_version + 1,
            run_after=sa.func.least(sa.func.coalesce(checkout_jobs.c.run_after, now()), now()),
            updated_at=now(),
        )
    )
