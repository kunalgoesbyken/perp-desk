import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog
from psycopg_pool import AsyncConnectionPool

from desk import config, obs
from desk.boot import boot
from desk.config import Network
from desk.data.lighter_rest import build_rest
from desk.data.news import http_client
from desk.data.recorder import Recorder
from desk.data.retention import run_retention
from desk.db import advisory_lock, connect, pool
from desk.exec.factory import build_venue
from desk.exec.reconcile import reconcile
from desk.exec.submit import Executor
from desk.exec.venue import Venue
from desk.settings import Settings

log = structlog.get_logger()
ACTOR = "serve"


class AlreadyServing(RuntimeError):
    pass


@dataclass
class LoopHealth:
    running: bool = False
    runs: int = 0
    failures: int = 0
    last_ok_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None


@dataclass
class Health:
    network: Network
    started_at: datetime | None = None
    booted_at: datetime | None = None
    boot_report_id: int | None = None
    stopping: bool = False
    loops: dict[str, LoopHealth] = field(default_factory=dict)


@dataclass(frozen=True)
class Loop:
    name: str
    body: Callable[[], Awaitable[None]]
    every_s: float
    graceful: bool = False


def _now() -> datetime:
    return datetime.now(UTC)


@asynccontextmanager
async def recorder(settings: Settings, db_pool: AsyncConnectionPool) -> AsyncIterator[Recorder]:
    networks = config.networks()
    sources = [networks.reference_network]
    if settings.network == "testnet":
        sources.append("testnet")
    rests = {name: build_rest(name) for name in sources}
    http = http_client()
    try:
        yield Recorder(db_pool, rests, networks.symbols, http=http)
    finally:
        await http.aclose()
        for rest in rests.values():
            await rest.aclose()


async def _executor_tick(settings: Settings, venue: Venue, health: Health) -> None:
    async with connect(settings.database_url, autocommit=True) as conn:
        ex = Executor(conn, venue)
        if health.booted_at is not None:
            await reconcile(ex, "watchdog", ACTOR, quiet=True)
            return
        report = await boot(ex)
        health.booted_at = ex.now()
        health.boot_report_id = report.report_id
        log.info(
            "serve.booted",
            report_id=report.report_id,
            applied=len(report.applied),
            diffs=len(report.diffs),
            protection=report.protection,
        )


async def _retention(settings: Settings) -> None:
    async with connect(settings.database_url) as conn:
        await run_retention(conn, _now())


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def _supervise(
    loop: Loop, state: LoopHealth, stop: asyncio.Event, scrub: Callable[[object], object]
) -> None:
    cfg = config.serve()
    delay = cfg.backoff_min_s
    while not stop.is_set():
        state.running = True
        try:
            await loop.body()
        except Exception as err:
            state.failures += 1
            state.last_error = str(scrub(f"{type(err).__name__}: {err}"))
            state.last_error_at = _now()
            log.exception("serve.loop_failed", loop=loop.name, retry_in_s=delay)
            wait, delay = delay, min(delay * 2, cfg.backoff_max_s)
        else:
            state.runs += 1
            state.last_ok_at = _now()
            wait, delay = loop.every_s, cfg.backoff_min_s
        finally:
            state.running = False
        await _sleep(stop, wait)


async def _run_loops(
    loops: list[Loop], health: Health, stop: asyncio.Event, scrub: Callable[[object], object]
) -> None:
    tasks: dict[Loop, asyncio.Task] = {}
    for loop in loops:
        health.loops[loop.name] = LoopHealth()
        tasks[loop] = asyncio.create_task(
            _supervise(loop, health.loops[loop.name], stop, scrub), name=f"serve.{loop.name}"
        )
    try:
        await stop.wait()
    finally:
        stop.set()
        health.stopping = True
        log.info("serve.stopping", grace_s=config.serve().shutdown_grace_s)
        for loop, task in tasks.items():
            if not loop.graceful:
                task.cancel()
        _, pending = await asyncio.wait(tasks.values(), timeout=config.serve().shutdown_grace_s)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        log.info("serve.stopped", cut_short=sorted(t.get_name() for t in pending))


async def run(settings: Settings, health: Health, stop: asyncio.Event) -> None:
    health.started_at = _now()
    scrub = obs.scrubber(settings.secret_values())
    db_pool = pool(settings.database_url)
    await db_pool.open()
    try:
        async with connect(settings.database_url, autocommit=True) as lock_conn:
            if not await advisory_lock(lock_conn, f"desk.serve:{settings.network}"):
                raise AlreadyServing(f"desk serve is already running for {settings.network}")
            venue = build_venue(settings.network, db_pool, "service")
            async with recorder(settings, db_pool) as rec:
                loops = [
                    Loop(
                        "executor",
                        lambda: _executor_tick(settings, venue, health),
                        config.execution().watchdog_every_s,
                        graceful=True,
                    ),
                    Loop("retention", lambda: _retention(settings), config.serve().retention_every_s),
                    Loop("recorder", rec.run, config.serve().backoff_min_s),
                ]
                log.info("serve.started", loops=[loop.name for loop in loops])
                await _run_loops(loops, health, stop, scrub)
    finally:
        await db_pool.close()
