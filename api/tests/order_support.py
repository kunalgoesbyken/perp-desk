from uuid import UUID

import psycopg

LEGAL = {
    "intent": {"checked", "rejected", "cancelled"},
    "checked": {"submitted", "rejected", "cancelled", "expired"},
    "submitted": {"acknowledged", "partially_filled", "filled", "rejected", "cancelled", "expired"},
    "acknowledged": {"partially_filled", "filled", "cancelled", "expired"},
    "partially_filled": {"partially_filled", "filled", "cancelled", "expired"},
    "filled": set(),
    "cancelled": set(),
    "rejected": set(),
    "expired": set(),
}
STATES = tuple(LEGAL)


async def make_order(
    conn: psycopg.AsyncConnection,
    state: str = "checked",
    approval: str = "not_required",
    network: str = "testnet",
    age_s: int = 0,
) -> UUID:
    row = await (
        await conn.execute(
            "insert into desk.orders (network, symbol, side, role, order_type, tif, reduce_only, "
            "base_amount, state, approval_status, actor, updated_at) "
            "values (%s, 'BTC', 'buy', 'entry', 'limit', 'gtt', false, 1, %s, %s, 'test', "
            "now() - make_interval(secs => %s)) returning id",
            (network, state, approval, age_s),
        )
    ).fetchone()
    await conn.commit()
    return row["id"]


async def snapshot(conn: psycopg.AsyncConnection, order_id: UUID) -> tuple[dict, list[dict]]:
    order = await (await conn.execute("select * from desk.orders where id = %s", (order_id,))).fetchone()
    events = await (
        await conn.execute("select * from desk.order_events where order_id = %s order by id", (order_id,))
    ).fetchall()
    await conn.commit()
    return order, events
