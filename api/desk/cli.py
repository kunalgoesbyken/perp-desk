import asyncio
import json
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime

import typer

from desk import config, obs, serve
from desk import settings as desk_settings
from desk.data.backfill import backfill
from desk.data.lighter_rest import build_rest
from desk.data.news import http_client
from desk.data.oi_archive import sync_oi
from desk.data.quality import health
from desk.db import connect, pool
from desk.exec.factory import VenueUnavailable, build_venue
from desk.exec.latency import latency_report
from desk.exec.monitor import plain
from desk.exec.reconcile import reconcile
from desk.exec.submit import Executor
from desk.migrate import migrate
from desk.risk.killswitch import engage, kill, rearm
from desk.risk.mainnet_lock import WrongPhrase, unlock

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

CLI_ACTOR = "operator:cli"
app = typer.Typer(no_args_is_help=True)
mainnet_app = typer.Typer(no_args_is_help=True)
app.add_typer(mainnet_app, name="mainnet", help="Mainnet lock controls.")


@app.callback()
def main() -> None:
    s = desk_settings.get()
    obs.configure(json=s.log_json, level=s.log_level, secrets=s.secret_values(), network=s.network)


@app.command("migrate")
def migrate_cmd() -> None:
    applied = asyncio.run(migrate(desk_settings.get().database_url))
    typer.echo(f"applied {len(applied)} migration(s)")


def _parse_until(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def _backfill(days: int | None, until: datetime | None) -> None:
    cfg = config.desk()["backfill"]
    reference = config.networks().reference_network
    rest = build_rest(reference)
    try:
        async with connect(desk_settings.get().database_url) as conn:
            result = await backfill(
                conn,
                rest,
                config.networks().symbols,
                cfg["intervals"],
                days or cfg["days"],
                until,
                source_network=reference,
            )
    finally:
        await rest.aclose()
    for series, inserted in result.inserted.items():
        typer.echo(f"{series}: {inserted} new rows")
    typer.echo(f"window {result.since.isoformat()} to {result.until.isoformat()}")
    for gap in result.gaps:
        typer.echo(f"GAP {gap['dataset']} {gap['symbol']} {gap['gap_start']} to {gap['gap_end']}")
    for series, first in result.late_start.items():
        typer.echo(f"short history {series}: starts {first.isoformat()}")
    typer.echo(f"{len(result.gaps)} gap(s) left")


@app.command("backfill")
def backfill_cmd(
    days: int | None = typer.Option(None, help="Window length in days; defaults to backfill.days."),
    until: str | None = typer.Option(None, help="ISO time; defaults to the last closed hour."),
) -> None:
    asyncio.run(_backfill(days, _parse_until(until)))


async def _sync_oi(days: int | None) -> None:
    cfg = config.desk()["backfill"]
    async with http_client() as client, connect(desk_settings.get().database_url) as conn:
        result = await sync_oi(conn, client, config.networks().symbols, days or cfg["days"])
    for day, rows in result.loaded.items():
        typer.echo(f"{day}: {rows} rows")
    for day, reason in result.missing.items():
        typer.echo(f"{day}: missing ({reason})")


@app.command("sync-oi")
def sync_oi_cmd(days: int | None = typer.Option(None, help="Days back from yesterday.")) -> None:
    asyncio.run(_sync_oi(days))


async def _record(seconds: float | None) -> None:
    settings = desk_settings.get()
    db_pool = pool(settings.database_url)
    await db_pool.open()
    try:
        async with serve.recorder(settings, db_pool) as recorder, asyncio.timeout(seconds):
            await recorder.run()
    except TimeoutError:
        typer.echo("record stopped after the requested time")
    finally:
        await db_pool.close()


@app.command("record")
def record_cmd(seconds: float | None = typer.Option(None, help="Stop after this many seconds.")) -> None:
    try:
        asyncio.run(_record(seconds))
    except KeyboardInterrupt:
        typer.echo("record stopped")


async def _serve() -> None:
    settings = desk_settings.get()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await serve.run(settings, serve.Health(network=settings.network), stop)


@app.command("serve")
def serve_cmd() -> None:
    try:
        asyncio.run(_serve())
    except (serve.AlreadyServing, VenueUnavailable) as err:
        typer.echo(str(err), err=True)
        raise typer.Exit(1) from err
    typer.echo("serve stopped")


async def _health() -> str:
    async with connect(desk_settings.get().database_url) as conn:
        report = await health(conn, datetime.now(UTC))
    return report.model_dump_json(indent=2)


@app.command("data-health")
def data_health_cmd() -> None:
    typer.echo(asyncio.run(_health()))


def _dump(value: object) -> str:
    return json.dumps(plain(value), indent=2)


@asynccontextmanager
async def _executor() -> AsyncIterator[Executor]:
    settings = desk_settings.get()
    db_pool = pool(settings.database_url)
    await db_pool.open()
    try:
        venue = build_venue(settings.network, db_pool, "cli")
        async with connect(settings.database_url, autocommit=True) as conn:
            yield Executor(conn, venue)
    finally:
        await db_pool.close()


async def _kill(flatten: bool) -> str:
    settings = desk_settings.get()
    try:
        async with _executor() as ex:
            report = await kill(ex, flatten=flatten, actor=CLI_ACTOR)
    except VenueUnavailable as err:
        async with connect(settings.database_url, autocommit=True) as conn:
            version = await engage(conn, settings.network, CLI_ACTOR)
        return f"kill switch engaged (version {version}); venue actions skipped: {err}"
    return _dump(asdict(report))


@app.command("kill")
def kill_cmd(flatten: bool = typer.Option(False, help="Also close every position.")) -> None:
    typer.echo(asyncio.run(_kill(flatten)))


async def _rearm() -> int:
    settings = desk_settings.get()
    async with connect(settings.database_url, autocommit=True) as conn:
        return await rearm(conn, settings.network, CLI_ACTOR)


@app.command("rearm")
def rearm_cmd() -> None:
    typer.echo(f"kill switch re-armed (version {asyncio.run(_rearm())})")


async def _reconcile() -> str:
    async with _executor() as ex:
        report = await reconcile(ex, "cli", CLI_ACTOR)
    return _dump(asdict(report))


@app.command("reconcile")
def reconcile_cmd() -> None:
    typer.echo(asyncio.run(_reconcile()))


async def _latency() -> str:
    settings = desk_settings.get()
    async with connect(settings.database_url) as conn:
        return _dump(await latency_report(conn, settings.network))


@app.command("latency")
def latency_cmd() -> None:
    typer.echo(asyncio.run(_latency()))


async def _unlock(phrase: str) -> bool:
    async with connect(desk_settings.get().database_url, autocommit=True) as conn:
        return await unlock(conn, phrase, CLI_ACTOR)


@mainnet_app.command("unlock")
def mainnet_unlock_cmd() -> None:
    phrase = typer.prompt("type the mainnet unlock phrase")
    try:
        changed = asyncio.run(_unlock(phrase))
    except WrongPhrase as err:
        typer.echo(str(err), err=True)
        raise typer.Exit(1) from err
    typer.echo("mainnet unlocked, approval mode forced" if changed else "mainnet was already unlocked")
