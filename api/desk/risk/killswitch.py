from dataclasses import dataclass, field
from decimal import Decimal

import structlog
from psycopg import AsyncConnection

from desk import config
from desk.alerts import alert
from desk.config import Network
from desk.exec import monitor, protect
from desk.exec.submit import Executor

log = structlog.get_logger()


class KillIncomplete(Exception):
    pass


@dataclass
class KillReport:
    version: int
    cancel_rounds: int = 0
    flattened: bool = False
    residual: dict[str, Decimal] = field(default_factory=dict)
    protection: dict[str, str] = field(default_factory=dict)


async def _set_killed(conn: AsyncConnection, network: Network, killed: bool, actor: str) -> int:
    async with conn.transaction():
        await conn.execute("select version from desk.desk_state where network = %s for update", (network,))
        row = await (
            await conn.execute(
                "update desk.desk_state set killed = %s, version = version + 1, updated_at = now(), "
                "updated_by = %s where network = %s returning version",
                (killed, actor, network),
            )
        ).fetchone()
    return int(row["version"])


async def engage(conn: AsyncConnection, network: Network, actor: str) -> int:
    version = await _set_killed(conn, network, True, actor)
    await alert(conn, network, "kill", "critical", f"kill switch engaged by {actor} (version {version})")
    return version


async def rearm(conn: AsyncConnection, network: Network, actor: str) -> int:
    version = await _set_killed(conn, network, False, actor)
    await alert(conn, network, "kill", "warn", f"kill switch re-armed by {actor} (version {version})")
    return version


async def cancel_until_empty(ex: Executor) -> int:
    rounds = config.execution().cancel_all_max_rounds
    for attempt in range(1, rounds + 1):
        await ex.cancel_all()
        if not await ex.venue.active_orders():
            return attempt
    raise KillIncomplete(f"active orders remain after {rounds} cancel-all rounds")


async def flatten_all(ex: Executor, actor: str) -> dict[str, Decimal]:
    for _ in range(config.execution().flatten_max_rounds):
        positions = await ex.venue.positions()
        if not positions:
            return {}
        for symbol in positions:
            try:
                await protect.flatten(ex, symbol, actor)
            except protect.PROTECT_ERRORS as err:
                log.warning("kill.flatten_failed", symbol=symbol, error=str(err))
    return {s: p.base for s, p in (await ex.venue.positions()).items()}


async def kill(ex: Executor, *, flatten: bool, actor: str) -> KillReport:
    report = KillReport(version=await engage(ex.conn, ex.network, actor))
    async with ex.locked():
        report.cancel_rounds = await cancel_until_empty(ex)
        if flatten:
            report.residual = await flatten_all(ex, actor)
            report.flattened = not report.residual
            await cancel_until_empty(ex)
        else:
            report.protection = await protect.watchdog(ex, actor)
    await monitor.sync(ex.conn, ex.venue, "kill")
    summary = (
        f"kill complete: {report.cancel_rounds} cancel round(s), "
        f"flattened={report.flattened}, residual={ {s: str(b) for s, b in report.residual.items()} }, "
        f"protection={report.protection}"
    )
    severity = "critical" if report.residual else "warn"
    await alert(ex.conn, ex.network, "kill", severity, summary)
    return report
