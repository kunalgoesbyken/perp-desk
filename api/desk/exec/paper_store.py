from datetime import datetime
from decimal import Decimal

from psycopg import AsyncConnection

from desk.exec.paper_engine import PaperPosition
from desk.exec.venue import VenueOrder

POSITIONS = (
    "select symbol, base, entry_px, margin, leverage, realized_pnl, funding_paid from paper.positions "
)


def unscale(value: int | None, decimals: int) -> Decimal | None:
    return None if value is None else Decimal(value).scaleb(-decimals)


def venue_order(row: dict) -> VenueOrder:
    return VenueOrder(
        client_order_index=row["client_order_index"],
        venue_order_index=row["venue_order_index"],
        symbol=row["symbol"],
        side=row["side"],
        order_type=row["order_type"],
        reduce_only=row["reduce_only"],
        base=row["base"],
        filled_base=row["filled_base"],
        avg_fill_px=row["avg_fill_px"],
        price=row["price"],
        trigger_price=row["trigger_price"],
        status=row["status"],
        expires_at=row["expires_at"],
    )


async def close_order(conn: AsyncConnection, row: dict, status: str, reason: str, ts: datetime) -> None:
    await conn.execute(
        "update paper.orders set status = %s, reason = %s, updated_at = %s where venue_order_index = %s",
        (status, reason, ts, row["venue_order_index"]),
    )


async def nonce(conn: AsyncConnection, api_key_index: int) -> int:
    await conn.execute(
        "insert into paper.nonces (api_key_index) values (%s) on conflict do nothing", (api_key_index,)
    )
    row = await (
        await conn.execute(
            "select next_nonce from paper.nonces where api_key_index = %s for update", (api_key_index,)
        )
    ).fetchone()
    return row["next_nonce"]


async def position(conn: AsyncConnection, symbol: str) -> PaperPosition:
    row = await (await conn.execute(POSITIONS + "where symbol = %s", (symbol,))).fetchone()
    return PaperPosition(**row) if row else PaperPosition(symbol=symbol)


async def open_positions(conn: AsyncConnection) -> list[PaperPosition]:
    rows = await (await conn.execute(POSITIONS + "where base <> 0 order by symbol")).fetchall()
    return [PaperPosition(**r) for r in rows]


async def save_position(conn: AsyncConnection, p: PaperPosition) -> None:
    await conn.execute(
        "insert into paper.positions "
        "(symbol, base, entry_px, margin, leverage, realized_pnl, funding_paid) "
        "values (%s, %s, %s, %s, %s, %s, %s) on conflict (symbol) do update set base = excluded.base, "
        "entry_px = excluded.entry_px, margin = excluded.margin, leverage = excluded.leverage, "
        "realized_pnl = excluded.realized_pnl, funding_paid = excluded.funding_paid",
        (p.symbol, p.base, p.entry_px, p.margin, p.leverage, p.realized_pnl, p.funding_paid),
    )


async def add_collateral(conn: AsyncConnection, delta: Decimal) -> None:
    await conn.execute("update paper.account set collateral = collateral + %s", (delta,))
