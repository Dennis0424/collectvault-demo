"""Checkout worker: lease due jobs, reconcile them through the shared module and report a heartbeat.

    uv run --locked python -m app.worker          # run until Ctrl+C or SIGTERM
    uv run --locked python -m app.worker --once   # one pass over due jobs, then exit

Needs COLLECTVAULT_DATABASE_URL (runtime login) and COLLECTVAULT_STRIPE_SECRET_KEY (sandbox only).
Job leases are fenced, so several workers or a restarted worker can run safely. A worker leases one job at a
time and renews that lease while the job is worked. Before every Stripe call it renews the lease again and
stops working the job if another worker has taken it, so a stalled process cannot keep calling Stripe.
"""

import argparse
import json
import logging
import os
import signal
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread

from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.config import LiveStripeKeyRefused, WorkerSettings
from app.db import postgres_engine
from app.integrations.stripe_gateway import (
    STRIPE_API_VERSION, FrozenCreate, IntentObservation, SessionObservation, StripeGateway, StripeSandboxGateway,
)
from app.modules.checkout.reconcile import Schedule, backoff, run_job
from app.modules.payments import jobs

logger = logging.getLogger("collectvault.worker")
LEASE_SECONDS = 120  # Renewed while a job is worked; a crashed worker's job is due again after this.
DEFAULT_HEARTBEAT = Path(__file__).resolve().parents[1] / ".local" / "checkout-worker-heartbeat.json"


class LeaseLost(Exception):
    """Another worker leased this job, so this worker must not make further provider calls for it."""


class LeaseKeeper:
    """Keep one job's lease alive while it is worked, and check it before each provider call.

    A background thread renews the lease every `renew_every` seconds. `check` renews it synchronously and raises
    `LeaseLost` once the token no longer matches. `renew_every=None` turns the thread off; tests use that to
    model a frozen process, whose lease lapses.
    """

    def __init__(self, engine: Engine, lease: jobs.Lease, *, lease_seconds: float, renew_every: float | None):
        self.engine = engine
        self.lease = lease
        self.lease_seconds = lease_seconds
        self.renew_every = renew_every
        self.lost = Event()
        self._stop = Event()
        self._thread: Thread | None = None

    def __enter__(self) -> "LeaseKeeper":
        if self.renew_every:
            self._thread = Thread(target=self._renew_loop, name="checkout-lease", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=15)

    def _renew(self) -> bool:
        if not self.lost.is_set() and jobs.renew(self.engine, self.lease, lease_seconds=self.lease_seconds):
            return True
        self.lost.set()
        return False

    def _renew_loop(self) -> None:
        while not self._stop.wait(self.renew_every):
            try:
                if not self._renew():
                    return
            except SQLAlchemyError as error:
                logger.warning("checkout lease renewal failed attempt_id=%s class=%s",
                               self.lease.attempt_id, type(error).__name__)

    def check(self) -> None:
        if not self._renew():
            raise LeaseLost(str(self.lease.attempt_id))


class FencedGateway:
    """A gateway that confirms the job's lease before every provider call."""

    def __init__(self, gateway: StripeGateway, check: Callable[[], None]):
        self._gateway = gateway
        self._check = check

    def create_session(self, request: FrozenCreate, idempotency_key: str) -> SessionObservation:
        self._check()
        return self._gateway.create_session(request, idempotency_key)

    def retrieve_session(self, session_id: str) -> SessionObservation:
        self._check()
        return self._gateway.retrieve_session(session_id)

    def retrieve_payment_intent(self, intent_id: str) -> IntentObservation:
        self._check()
        return self._gateway.retrieve_payment_intent(intent_id)

    def expire_session(self, session_id: str) -> SessionObservation:
        self._check()
        return self._gateway.expire_session(session_id)


class CheckoutWorker:
    def __init__(
        self, engine: Engine, gateway: StripeGateway, *, batch: int = 5, lease_seconds: float = LEASE_SECONDS,
        heartbeat_path: Path | None = None, idle_seconds: float = 1.0, renew: bool = True,
    ):
        self.engine = engine
        self.gateway = gateway
        self.batch = batch
        self.lease_seconds = lease_seconds
        # Renew three times per lease. `renew=False` turns off only the background renewal.
        self.renew_every = lease_seconds / 3 if renew else None
        self.heartbeat_path = heartbeat_path
        self.idle_seconds = idle_seconds
        self.processed = 0
        self.failures = 0

    def _work(self, lease: jobs.Lease) -> Schedule | None:
        """Run one leased job. None means the lease was lost and the job belongs to another worker now."""
        keeper = LeaseKeeper(self.engine, lease, lease_seconds=self.lease_seconds, renew_every=self.renew_every)
        with keeper:
            try:
                return run_job(self.engine, FencedGateway(self.gateway, keeper.check), lease.attempt_id)
            except LeaseLost:
                logger.info("checkout lease lost attempt_id=%s", lease.attempt_id)
                return None
            except Exception as error:  # noqa: BLE001 - keep the loop alive and log only the class.
                logger.error("checkout job failed attempt_id=%s class=%s", lease.attempt_id, type(error).__name__)
                return Schedule(backoff(3), failed=True, error_code="internal_error")

    def run_once(self) -> int:
        """Work up to `batch` due jobs, each under its own lease, and return how many were leased."""
        worked: list = []
        while len(worked) < self.batch:
            leases = jobs.lease_due(self.engine, limit=1, lease_seconds=self.lease_seconds, exclude=worked)
            if not leases:
                break
            lease = leases[0]
            worked.append(lease.attempt_id)
            schedule = self._work(lease)
            self.processed += 1
            if schedule is None:
                continue
            if schedule.failed:
                self.failures += 1
            if not jobs.complete(
                self.engine, lease, delay=schedule.delay, failed=schedule.failed, error_code=schedule.error_code,
            ):
                logger.info("checkout lease superseded attempt_id=%s", lease.attempt_id)
        return len(worked)

    def beat(self):
        if self.heartbeat_path is None:
            return
        self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
        staging = self.heartbeat_path.with_suffix(".tmp")
        staging.write_text(json.dumps({
            "pid": os.getpid(), "beat_at": datetime.now(timezone.utc).isoformat(),
            "processed": self.processed, "failures": self.failures, "stripe_api_version": STRIPE_API_VERSION,
        }))
        os.replace(staging, self.heartbeat_path)

    def run(self, stop: Event):
        logger.info("checkout worker started pid=%s", os.getpid())
        while not stop.is_set():
            try:
                leased = self.run_once()
            except SQLAlchemyError as error:
                logger.error("checkout worker database error class=%s", type(error).__name__)
                leased = 0
                stop.wait(5)
            self.beat()
            if not leased:
                stop.wait(self.idle_seconds)
        logger.info("checkout worker stopped processed=%s", self.processed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="Process due jobs once and exit.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = WorkerSettings.from_env()
    except (KeyError, ValueError, LiveStripeKeyRefused) as error:
        logger.error("checkout worker refused to start: %s", error if not isinstance(error, KeyError) else "missing database URL")
        return 2
    heartbeat = Path(os.environ.get("COLLECTVAULT_WORKER_HEARTBEAT_FILE") or DEFAULT_HEARTBEAT)
    engine = postgres_engine(settings.database_url)
    gateway = StripeSandboxGateway(settings.stripe_secret_key)
    worker = CheckoutWorker(engine, gateway, heartbeat_path=heartbeat)
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    try:
        if args.once:
            worker.run_once()
            worker.beat()
        else:
            worker.run(stop)
    finally:
        gateway.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
