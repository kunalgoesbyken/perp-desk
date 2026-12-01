from decimal import Decimal
from uuid import UUID

from psycopg import AsyncConnection

from desk import config
from desk.config import Network
from desk.exec.issue import issue
from desk.exec.orders import transition
from desk.exec.submit import Executor, OrderRef, Submitted
from desk.exec.units import Side, closing_side
from desk.exec.venue import Issued
from desk.risk.gate import ApprovalInvalid, ApprovalRequired, ApprovedOrder, GateRejected
from desk.risk.models import OrderRequest

ONE = Decimal(1)
BPS = Decimal(10_000)


class NoPosition(LookupError):
    pass


def worst_price(px: Decimal, side: Side, bps: Decimal) -> Decimal:
    return px * (ONE + bps / BPS) if side == "buy" else px * (ONE - bps / BPS)


async def create_group(
    conn: AsyncConnection,
    network: Network,
    symbol: str,
    side: Side,
    *,
    leverage: Decimal,
    stop_px: Decimal,
    tp_px: Decimal | None,
    decision_id: UUID | None = None,
) -> UUID:
    async with conn.transaction():
        row = await (
            await conn.execute(
                "insert into desk.order_groups "
                "(network, decision_id, symbol, side, leverage, stop_px, tp_px) "
                "values (%s, %s, %s, %s, %s, %s, %s) returning id",
                (network, decision_id, symbol, side, leverage, stop_px, tp_px),
            )
        ).fetchone()
    return row["id"]


async def create_order(
    conn: AsyncConnection,
    request: OrderRequest,
    role: str,
    actor: str,
    group_id: UUID | None = None,
    approval_status: str = "not_required",
) -> OrderRef:
    async with conn.transaction():
        row = await (
            await conn.execute(
                "insert into desk.orders (network, group_id, symbol, side, role, order_type, tif, "
                "reduce_only, base_amount, price, trigger_price, approval_status, actor) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "returning id, client_order_index",
                (
                    request.network,
                    group_id,
                    request.symbol,
                    request.side,
                    role,
                    request.order_type,
                    request.tif,
                    request.reduce_only,
                    request.size,
                    request.price,
                    request.trigger_price,
                    approval_status,
                    actor,
                ),
            )
        ).fetchone()
    return OrderRef(id=row["id"], client_order_index=row["client_order_index"])


async def prepare(
    ex: Executor,
    request: OrderRequest,
    role: str,
    actor: str,
    group_id: UUID | None = None,
    approver: str | None = None,
) -> tuple[OrderRef, Issued]:
    ref = await create_order(
        ex.conn, request, role, actor, group_id, "approved" if approver else "not_required"
    )
    try:
        issued = await issue(ex.conn, ex.venue, request, ref.id, actor, ex.now(), approver)
    except (GateRejected, ApprovalRequired, ApprovalInvalid) as err:
        await transition(ex.conn, ref.id, "rejected", "gate", {"error": str(err)})
        raise
    await transition(ex.conn, ref.id, "checked", "gate", {"audit_id": issued.audit_id})
    return ref, issued


async def place(
    ex: Executor,
    request: OrderRequest,
    role: str,
    actor: str,
    group_id: UUID | None = None,
    approver: str | None = None,
) -> Submitted:
    ref, issued = await prepare(ex, request, role, actor, group_id, approver)
    return await ex.submit(issued, ref)


async def open_position(
    ex: Executor,
    request: OrderRequest,
    *,
    stop_px: Decimal,
    tp_px: Decimal | None,
    actor: str,
    approver: str | None = None,
    decision_id: UUID | None = None,
) -> Submitted:
    group_id = await create_group(
        ex.conn,
        request.network,
        request.symbol,
        request.side,
        leverage=request.leverage,
        stop_px=stop_px,
        tp_px=tp_px,
        decision_id=decision_id,
    )
    ref, issued = await prepare(ex, request, "entry", actor, group_id, approver)
    if not isinstance(issued, ApprovedOrder):
        raise TypeError("an entry must be an approved opening order")
    await ex.set_leverage(issued)
    return await ex.submit(issued, ref)


async def partial_close(
    ex: Executor, symbol: str, actor: str, approver: str | None, fraction: Decimal | None = None
) -> Submitted:
    cfg = config.execution()
    position = (await ex.venue.positions()).get(symbol)
    mark = await ex.venue.mark(symbol)
    if position is None or mark is None:
        raise NoPosition(f"no {symbol} position or mark to reduce against")
    side = closing_side(position.base)
    request = OrderRequest(
        network=ex.network,
        symbol=symbol,
        side=side,
        order_class="reduce_only",
        order_type="market",
        tif="ioc",
        size=abs(position.base) * (fraction or cfg.partial_close_fraction),
        price=worst_price(mark.px, side, cfg.market_slippage_bps),
        reduce_only=True,
        leverage=ONE,
    )
    return await place(ex, request, "reduce", actor, approver=approver)
