from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

import structlog
from psycopg import AsyncConnection

from desk import config
from desk.alerts import alert
from desk.config import Network
from desk.exec.groups import ONE, place
from desk.exec.journal import NonceInFlight
from desk.exec.submit import Executor, Submitted
from desk.exec.units import OrderType, Side, UnitsError, closing_side, opening_side, worst_price
from desk.exec.venue import VenueOrder, VenueRejected, VenueTimeout
from desk.risk.gate import GateRejected
from desk.risk.models import TRIGGER_TYPES, OrderRequest

log = structlog.get_logger()
ROLES = {"stop_loss": "stop", "take_profit": "tp"}


class ProtectionFailed(Exception):
    pass


PROTECT_ERRORS = (GateRejected, VenueRejected, VenueTimeout, UnitsError, NonceInFlight, ProtectionFailed)


@dataclass(frozen=True)
class Levels:
    group_id: UUID | None
    stop: Decimal | None
    tp: Decimal | None


async def levels(conn: AsyncConnection, network: Network, symbol: str, side: Side) -> Levels:
    row = await (
        await conn.execute(
            "select g.id, g.stop_px, g.tp_px from desk.order_groups g where g.network = %s and g.symbol = %s "
            "and g.side = %s and g.stop_px is not null and exists (select 1 from desk.orders o "
            "where o.group_id = g.id and o.role = 'entry' and o.filled_base > 0) "
            "order by g.created_at desc limit 1",
            (network, symbol, side),
        )
    ).fetchone()
    return Levels(row["id"], row["stop_px"], row["tp_px"]) if row else Levels(None, None, None)


def protective_request(
    network: Network,
    symbol: str,
    side: Side,
    size: Decimal,
    order_type: OrderType,
    price: Decimal,
    trigger: Decimal | None = None,
) -> OrderRequest:
    return OrderRequest(
        network=network,
        symbol=symbol,
        side=side,
        order_class="protective",
        order_type=order_type,
        tif="ioc",
        size=size,
        price=price,
        trigger_price=trigger,
        reduce_only=True,
        leverage=ONE,
    )


def _covered(orders: list[VenueOrder], side: Side, size: Decimal, rearm_after: datetime) -> bool:
    if not orders or any(o.side != side for o in orders):
        return False
    if any(o.expires_at is not None and o.expires_at <= rearm_after for o in orders):
        return False
    return sum((o.remaining for o in orders), Decimal(0)) == size


def _accepted(result: Submitted) -> Submitted:
    if result.state != "acknowledged":
        raise ProtectionFailed(f"protective order {result.client_order_index} ended {result.state}")
    return result


async def _place(
    ex: Executor,
    symbol: str,
    side: Side,
    size: Decimal,
    kind: OrderType,
    trigger: Decimal,
    actor: str,
    group: UUID | None,
) -> None:
    price = worst_price(trigger, side, config.execution().market_slippage_bps)
    request = protective_request(ex.network, symbol, side, size, kind, price, trigger)
    _accepted(await place(ex, request, ROLES[kind], actor, group))


async def _stop_level(ex: Executor, symbol: str, side: Side, stop: Decimal | None) -> Decimal:
    if stop is not None:
        return stop
    mark = await ex.venue.mark(symbol)
    if mark is None:
        raise ProtectionFailed(f"no mark to place a fallback stop for {symbol}")
    return worst_price(mark.px, side, config.execution().fallback_stop_bps)


async def cover(ex: Executor, symbol: str, actor: str) -> list[str]:
    cfg = config.execution()
    position = (await ex.venue.positions()).get(symbol)
    live = [
        o
        for o in await ex.venue.active_orders()
        if o.symbol == symbol and o.reduce_only and o.order_type in TRIGGER_TYPES
    ]
    if position is None:
        for o in live:
            await ex.cancel(symbol, o.client_order_index)
        return [f"cancelled {len(live)} orphan"] if live else []
    side, size = closing_side(position.base), abs(position.base)
    found = await levels(ex.conn, ex.network, symbol, opening_side(position.base))
    rearm_after = ex.now() + timedelta(hours=cfg.stop_rearm_before_h)
    placed: list[str] = []
    for kind, trigger in (
        ("stop_loss", await _stop_level(ex, symbol, side, found.stop)),
        ("take_profit", found.tp),
    ):
        mine = [o for o in live if o.order_type == kind]
        if trigger is None or _covered(mine, side, size, rearm_after):
            continue
        try:
            await _place(ex, symbol, side, size, kind, trigger, actor, found.group_id)
        except PROTECT_ERRORS as err:
            if kind == "stop_loss":
                raise
            await alert(ex.conn, ex.network, "protection", "warn", f"{symbol} take-profit not placed: {err}")
            continue
        for o in mine:
            await ex.cancel(symbol, o.client_order_index)
        placed.append(kind)
    return placed


async def flatten(ex: Executor, symbol: str, actor: str) -> Submitted | None:
    position = (await ex.venue.positions()).get(symbol)
    if position is None:
        return None
    mark = await ex.venue.mark(symbol)
    if mark is None:
        raise ProtectionFailed(f"no mark to flatten {symbol}")
    side = closing_side(position.base)
    price = worst_price(mark.px, side, config.execution().market_slippage_bps)
    request = protective_request(ex.network, symbol, side, abs(position.base), "market", price)
    return _accepted(await place(ex, request, "flatten", actor))


async def watchdog(ex: Executor, actor: str) -> dict[str, str]:
    attempts = config.execution().watchdog_max_failures
    positions = await ex.venue.positions()
    orphans = {
        o.symbol for o in await ex.venue.active_orders() if o.reduce_only and o.order_type in TRIGGER_TYPES
    }
    outcome: dict[str, str] = {}
    for symbol in sorted(set(positions) | orphans):
        errors: list[str] = []
        for _ in range(attempts):
            try:
                outcome[symbol] = ", ".join(await cover(ex, symbol, actor)) or "covered"
                break
            except PROTECT_ERRORS as err:
                errors.append(str(err))
                log.warning("watchdog.cover_failed", symbol=symbol, error=str(err))
        else:
            outcome[symbol] = await _give_up(ex, symbol, actor, errors)
    return outcome


async def _give_up(ex: Executor, symbol: str, actor: str, errors: list[str]) -> str:
    await alert(
        ex.conn,
        ex.network,
        "protection",
        "critical",
        f"{symbol} has no resting stop after {len(errors)} attempts ({errors[-1]}), flattening",
    )
    try:
        await flatten(ex, symbol, actor)
    except PROTECT_ERRORS as err:
        await alert(ex.conn, ex.network, "protection", "critical", f"{symbol} flatten failed: {err}")
        return "unprotected"
    return "flattened"
