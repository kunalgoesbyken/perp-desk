from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from desk import config
from desk.alerts import alert
from desk.config import Network
from desk.exec.orders import EDGES, LIVE_STATES, transition
from desk.exec.venue import Fill, Venue, VenueOrder

FILLS_CURSOR = "fills"


@dataclass
class SyncResult:
    fills: list[Fill] = field(default_factory=list)
    applied: list[dict] = field(default_factory=list)
    diffs: list[dict] = field(default_factory=list)
    missing: list[dict] = field(default_factory=list)


def plain(value: object) -> object:
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


def target_state(order: VenueOrder) -> str:
    if order.status in ("filled", "cancelled", "expired"):
        return order.status
    return "partially_filled" if order.filled_base > 0 else "acknowledged"


async def advance(conn: AsyncConnection, row: dict, order: VenueOrder, source: str) -> tuple[str, dict]:
    target = target_state(order)
    local_filled = row["filled_base"]
    record = plain(
        {
            "kind": "order_state",
            "order_id": row["id"],
            "client_order_index": row["client_order_index"],
            "local_state": row["state"],
            "venue_status": order.status,
            "target_state": target,
            "local_filled": local_filled,
            "venue_filled": order.filled_base,
        }
    )
    if order.filled_base < local_filled:
        return "diff", record
    grew = order.filled_base > local_filled
    if target == row["state"] and not grew:
        return "same", record
    if target in EDGES[row["state"]] and (target != "partially_filled" or grew):
        fields = {
            "venue_order_index": order.venue_order_index,
            "filled_base": order.filled_base,
            "avg_fill_px": order.avg_fill_px,
        }
        await transition(conn, row["id"], target, source, record, fields)
        return "applied", record
    return "diff", record


async def live_orders(conn: AsyncConnection, network: Network) -> list[dict]:
    return await (
        await conn.execute(
            "select id, client_order_index, symbol, state, filled_base from desk.orders "
            "where network = %s and state = any(%s) order by created_at",
            (network, list(LIVE_STATES)),
        )
    ).fetchall()


async def venue_orders(venue: Venue, cois: Sequence[int]) -> dict[int, VenueOrder]:
    batch = config.execution().coi_batch
    found: dict[int, VenueOrder] = {}
    for start in range(0, len(cois), batch):
        found.update(await venue.orders_by_coi(cois[start : start + batch]))
    return found


async def _cursor(conn: AsyncConnection, network: Network) -> str | None:
    row = await (
        await conn.execute(
            "select value from desk.venue_cursors where network = %s and name = %s", (network, FILLS_CURSOR)
        )
    ).fetchone()
    return row["value"] if row else None


async def ingest_fills(conn: AsyncConnection, venue: Venue) -> list[Fill]:
    page = await venue.fills(await _cursor(conn, venue.network))
    new: list[Fill] = []
    async with conn.transaction():
        for f in page.fills:
            row = await (
                await conn.execute(
                    "insert into desk.fills (network, order_id, venue_trade_id, symbol, side, base, price, "
                    "fee, ts) values (%s, (select id from desk.orders where network = %s and "
                    "client_order_index = %s), %s, %s, %s, %s, %s, %s, %s) "
                    "on conflict do nothing returning id",
                    (
                        venue.network,
                        venue.network,
                        f.client_order_index,
                        f.trade_id,
                        f.symbol,
                        f.side,
                        f.base,
                        f.price,
                        f.fee,
                        f.ts,
                    ),
                )
            ).fetchone()
            if row:
                new.append(f)
        if page.cursor is not None:
            await conn.execute(
                "insert into desk.venue_cursors (network, name, value) values (%s, %s, %s) "
                "on conflict (network, name) do update set value = excluded.value, updated_at = now()",
                (venue.network, FILLS_CURSOR, page.cursor),
            )
    for f in new:
        await alert(conn, venue.network, "fill", "info", f"fill {f.symbol} {f.side} {f.base} @ {f.price}")
    return new


async def sync(conn: AsyncConnection, venue: Venue, source: str) -> SyncResult:
    result = SyncResult(fills=await ingest_fills(conn, venue))
    rows = await live_orders(conn, venue.network)
    found = await venue_orders(venue, [r["client_order_index"] for r in rows])
    for row in rows:
        order = found.get(row["client_order_index"])
        if order is None:
            result.missing.append(row)
            continue
        outcome, record = await advance(conn, row, order, source)
        if outcome == "applied":
            result.applied.append(record)
        elif outcome == "diff":
            result.diffs.append(record)
    return result


async def local_bases(conn: AsyncConnection, network: Network) -> dict[str, Decimal]:
    rows = await (
        await conn.execute(
            "select symbol, sum(case when side = 'buy' then base else -base end) as base "
            "from desk.fills where network = %s group by symbol",
            (network,),
        )
    ).fetchall()
    return {r["symbol"]: r["base"] for r in rows}


async def report(
    conn: AsyncConnection, network: Network, trigger: str, diffs: list[dict], applied: list[dict]
) -> int:
    async with conn.transaction():
        row = await (
            await conn.execute(
                "insert into desk.reconcile_reports (network, trigger, diffs, applied) "
                "values (%s, %s, %s, %s) returning id",
                (network, trigger, Jsonb(plain(diffs)), Jsonb(plain(applied))),
            )
        ).fetchone()
    return int(row["id"])
