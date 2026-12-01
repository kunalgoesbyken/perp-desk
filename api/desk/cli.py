import asyncio
import sys
from datetime import UTC, datetime

import typer

from desk import config, obs
from desk import settings as desk_settings
from desk.data.backfill import backfill
from desk.data.lighter_rest import build_rest
from desk.data.news import http_client
from desk.data.oi_archive import sync_oi
from desk.data.quality import health
from desk.data.recorder import Recorder
from desk.db import connect, pool
from desk.migrate import migrate

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

app = typer.Typer(no_args_is_help=True)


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
    networks = config.networks()
    sources = [networks.reference_network]
    if settings.network == "testnet":
        sources.append("testnet")
    db_pool = pool(settings.database_url)
    await db_pool.open()
    rests = {name: build_rest(name) for name in sources}
    http = http_client()
    try:
        async with asyncio.timeout(seconds):
            await Recorder(db_pool, rests, networks.symbols, http=http).run()
    except TimeoutError:
        typer.echo("record stopped after the requested time")
    finally:
        await http.aclose()
        for rest in rests.values():
            await rest.aclose()
        await db_pool.close()


@app.command("record")
def record_cmd(seconds: float | None = typer.Option(None, help="Stop after this many seconds.")) -> None:
    try:
        asyncio.run(_record(seconds))
    except KeyboardInterrupt:
        typer.echo("record stopped")


async def _health() -> str:
    async with connect(desk_settings.get().database_url) as conn:
        report = await health(conn, datetime.now(UTC))
    return report.model_dump_json(indent=2)


@app.command("data-health")
def data_health_cmd() -> None:
    typer.echo(asyncio.run(_health()))
