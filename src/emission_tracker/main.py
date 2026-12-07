import logging
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI

from emission_tracker.bot.scheduler import build_scheduler
from emission_tracker.bot.balances import BalanceRunner
from emission_tracker.bot.snapshot import take_snapshot
from emission_tracker.config import AppConfig
from emission_tracker.db import (
    cleanup_orphaned_snapshots,
    cleanup_stranded_actions,
    init_schema,
    sync_team,
)
from emission_tracker.gradients_client import GradientsClient
from emission_tracker.rate_limiter import TokenBucket
from emission_tracker.taostats_client import TaoStatsClient
from emission_tracker.web.errors import install_error_handlers
from emission_tracker.web.price import AlphaPriceCache
from emission_tracker.web.routes_api import router as api_router
from emission_tracker.web.signer_client import SignerClient
from emission_tracker.web.routes_auth import register_auth
from emission_tracker.web.routes_pages import register_pages

log = logging.getLogger(__name__)


def _setup_logging() -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def create_app(
    config_path: Path = Path("config.yaml"),
    env_path: Path = Path(".env"),
) -> FastAPI:
    _setup_logging()
    # Allow overriding config + env paths via env vars — useful for running
    # a parallel dev server with config.dev.yaml + data/dev.db while the
    # production tracker keeps running unchanged.
    config_path = Path(os.environ.get("EMISSION_CONFIG_PATH") or config_path)
    env_path = Path(os.environ.get("EMISSION_ENV_PATH") or env_path)
    config = AppConfig.load(yaml_path=config_path, env_path=env_path)

    db_path = config.database.path
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    rate_limiter = TokenBucket(capacity=5, refill_per_second=5 / 60)
    client = TaoStatsClient(api_key=config.taostats_api_key.get_secret_value())
    gradients = GradientsClient()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Long-lived connection for web routes; check_same_thread=False because
        # FastAPI runs sync handlers on a thread pool.
        long_lived_conn = sqlite3.connect(
            db_path,
            check_same_thread=False,
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        long_lived_conn.row_factory = sqlite3.Row
        long_lived_conn.execute("PRAGMA foreign_keys = ON")
        init_schema(long_lived_conn)
        cleaned = cleanup_orphaned_snapshots(long_lived_conn)
        if cleaned:
            log.info("marked %d orphaned in_progress snapshot(s) as failed", cleaned)
        stranded = cleanup_stranded_actions(long_lived_conn)
        if stranded:
            # Warning, not info: each one is a money-moving call whose
            # outcome nobody knows, and the chain is the only place to
            # find out.
            log.warning(
                "marked %d interrupted signed action(s) as failed — "
                "verify on-chain what actually happened", stranded,
            )
        sync_team(long_lived_conn, config.team, subnet_id=config.subnet_id)
        app.state.db_conn = long_lived_conn
        # Expose config so admin gating (web/auth.py) can read admin_users
        app.state.config = config
        app.state.alpha_price = AlphaPriceCache(
            client=client,
            rate_limiter=rate_limiter,
            subnet_id=config.subnet_id,
        )

        # Scheduler with its own connection per job
        def conn_factory():
            c = sqlite3.connect(db_path, detect_types=sqlite3.PARSE_DECLTYPES)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            return c

        # One runner for both the admin button and the startup seed, so a
        # click can never overlap a run already in flight.
        app.state.signer = SignerClient(config.signer_socket)
        app.state.balance_runner = BalanceRunner(
            conn_factory=conn_factory,
            taostats=client,
            gradients=gradients,
            rate_limiter=rate_limiter,
            request_interval_seconds=config.polling.request_interval_seconds,
            subnet_id=config.subnet_id,
            # Wallet figures come from the chain through the signer when
            # it answers, and from TaoStats when it does not.
            signer=app.state.signer,
        )

        scheduler = build_scheduler(
            config, conn_factory, client, rate_limiter, gradients=gradients,
            signer=app.state.signer,
        )
        scheduler.start()

        if config.polling.run_on_startup:
            # A restart soon after a snapshot would add a second epoch's worth
            # of emission for less than one epoch of time, so only seed the
            # snapshot when the last one is a full interval old.
            if snapshot_is_due(conn_factory, config.polling.interval_minutes):
                scheduler.add_job(
                    lambda: _safe_snapshot(
                        conn_factory, client, rate_limiter,
                        config.subnet_id, config.polling.request_interval_seconds,
                    ),
                    id="initial_run",
                )
            # Balances refresh only once a day, and an interval job's first
            # run is one full interval away — without this the coldkey cards
            # would sit empty for 24 hours after every restart.
            scheduler.add_job(
                app.state.balance_runner.start,
                id="initial_balance_run",
            )

        try:
            yield
        finally:
            scheduler.shutdown(wait=False)
            client.close()
            gradients.close()
            long_lived_conn.close()

    app = FastAPI(lifespan=lifespan)
    install_error_handlers(app)
    register_auth(app)
    app.include_router(api_router, prefix="/api")
    register_pages(app)
    return app


def snapshot_is_due(conn_factory, interval_minutes: int, now: datetime | None = None) -> bool:
    """True when no snapshot exists yet, or the latest is a full interval old.

    Snapshots are one epoch each, so a snapshot taken shortly after a restart
    would count a whole epoch for a fraction of one. Ids follow time order
    (see db.py), so the highest id is the latest snapshot.
    """
    conn = conn_factory()
    try:
        row = conn.execute(
            "SELECT taken_at FROM snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return True
    # The connection parses TIMESTAMP columns, so this is usually a datetime already.
    last = row[0] if isinstance(row[0], datetime) else datetime.fromisoformat(row[0])
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return now - last >= timedelta(minutes=interval_minutes)


def _safe_snapshot(conn_factory, client, rate_limiter, subnet_id, request_interval_seconds):
    """Run a single snapshot, swallowing exceptions (don't crash scheduler)."""
    conn = conn_factory()
    try:
        take_snapshot(
            conn=conn,
            client=client,
            rate_limiter=rate_limiter,
            subnet_id=subnet_id,
            request_interval_seconds=request_interval_seconds,
        )
    except Exception:
        log.exception("initial snapshot run failed")
    finally:
        conn.close()
