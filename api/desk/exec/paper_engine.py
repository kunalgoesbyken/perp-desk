from dataclasses import dataclass, replace
from decimal import Decimal

from desk.data.marks import Touch
from desk.exec.units import BPS, OrderType, Side, closing_side, worst_price

ZERO = Decimal(0)
ONE = Decimal(1)


@dataclass(frozen=True)
class PaperPosition:
    symbol: str
    base: Decimal = ZERO
    entry_px: Decimal = ZERO
    margin: Decimal = ZERO
    leverage: Decimal = ONE
    realized_pnl: Decimal = ZERO
    funding_paid: Decimal = ZERO


@dataclass(frozen=True)
class FillEffect:
    position: PaperPosition
    realized: Decimal


def signed(side: Side, base: Decimal) -> Decimal:
    return base if side == "buy" else -base


def taker_px(side: Side, touch: Touch, mark: Decimal, slippage_bps: Decimal) -> Decimal:
    worst = max(touch.ask, mark) if side == "buy" else min(touch.bid, mark)
    return worst_price(worst, side, slippage_bps)


def within_limit(side: Side, px: Decimal, limit: Decimal) -> bool:
    return px <= limit if side == "buy" else px >= limit


def limit_crossed(side: Side, limit: Decimal, mark: Decimal) -> bool:
    return mark <= limit if side == "buy" else mark >= limit


def triggered(order_type: OrderType, side: Side, trigger: Decimal, mark: Decimal) -> bool:
    falls = (order_type == "stop_loss") == (side == "sell")
    return mark <= trigger if falls else mark >= trigger


def reducible(position_base: Decimal, side: Side, base: Decimal) -> Decimal:
    if position_base == 0 or closing_side(position_base) != side:
        return ZERO
    return min(base, abs(position_base))


def apply_fill(pos: PaperPosition, side: Side, base: Decimal, px: Decimal) -> FillEffect:
    delta = signed(side, base)
    old = pos.base
    new = old + delta
    if old == 0 or (old > 0) == (delta > 0):
        entry = (abs(old) * pos.entry_px + base * px) / abs(new)
        moved = replace(pos, base=new, entry_px=entry, margin=pos.margin + base * px / pos.leverage)
        return FillEffect(moved, ZERO)
    closed = min(abs(old), base)
    realized = closed * (px - pos.entry_px) * (ONE if old > 0 else -ONE)
    if new == 0 or (new > 0) == (old > 0):
        margin = pos.margin * abs(new) / abs(old)
        entry = pos.entry_px if new != 0 else ZERO
    else:
        margin = abs(new) * px / pos.leverage
        entry = px
    moved = replace(pos, base=new, entry_px=entry, margin=margin, realized_pnl=pos.realized_pnl + realized)
    return FillEffect(moved, realized)


def funding_payment(base: Decimal, mark: Decimal, rate_per_hour: Decimal) -> Decimal:
    return base * mark * rate_per_hour


def apply_funding(pos: PaperPosition, payment: Decimal) -> PaperPosition:
    margin = pos.margin - payment if pos.base != 0 else pos.margin
    return replace(pos, margin=margin, funding_paid=pos.funding_paid + payment)


def fee(base: Decimal, px: Decimal, bps: Decimal) -> Decimal:
    return base * px * bps / BPS


def upnl(pos: PaperPosition, mark: Decimal) -> Decimal:
    return pos.base * (mark - pos.entry_px)


def liquidation_px(pos: PaperPosition, mmf: Decimal) -> Decimal | None:
    if pos.base == 0:
        return None
    direction = ONE if pos.base > 0 else -ONE
    return max((pos.entry_px - pos.margin / pos.base) / (ONE - direction * mmf), ZERO)


def liquidated(pos: PaperPosition, liq_px: Decimal | None, mark: Decimal) -> bool:
    if liq_px is None or liq_px <= 0:
        return False
    return mark <= liq_px if pos.base > 0 else mark >= liq_px
