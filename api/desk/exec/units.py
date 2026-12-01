from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Side = Literal["buy", "sell"]
PriceRole = Literal["limit", "stop_loss", "take_profit"]
OrderType = Literal["market", "limit", "stop_loss", "take_profit"]

PRICE_MAX = 2**32 - 1
BASE_MAX = 2**48 - 1
MAX_ADJUSTED = 40
BPS = Decimal(10_000)

_EXACT = Context(prec=120)

_ROUNDING = {
    ("buy", "limit"): ROUND_FLOOR,
    ("sell", "limit"): ROUND_CEILING,
    ("sell", "stop_loss"): ROUND_FLOOR,
    ("buy", "stop_loss"): ROUND_CEILING,
    ("sell", "take_profit"): ROUND_CEILING,
    ("buy", "take_profit"): ROUND_FLOOR,
}


class MarketMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    market_index: int
    size_decimals: int = Field(ge=0)
    price_decimals: int = Field(ge=0)
    min_base_amount: Decimal = Field(gt=0)
    min_quote_amount: Decimal = Field(gt=0)


class UnitsError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class ScaledOrder:
    base_amount: int
    price: int
    trigger_price: int | None
    notional: Decimal


def closing_side(base: Decimal) -> Side:
    return "sell" if base > 0 else "buy"


def opening_side(base: Decimal) -> Side:
    return "buy" if base > 0 else "sell"


def worst_price(px: Decimal, side: Side, bps: Decimal) -> Decimal:
    return px * (1 + bps / BPS) if side == "buy" else px * (1 - bps / BPS)


def _positive(value: Decimal, name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite() or value <= 0:
        raise UnitsError("non_positive", f"{name} must be a positive finite number, got {value}")


def _scale(value: Decimal, decimals: int, rounding: str, overflow: str) -> int:
    if value.adjusted() > MAX_ADJUSTED:
        raise UnitsError(overflow, f"{value} is out of range")
    return int(_EXACT.scaleb(value, decimals).to_integral_value(rounding=rounding))


def scale_size(meta: MarketMeta, size: Decimal) -> int:
    _positive(size, "size")
    base = _scale(size, meta.size_decimals, ROUND_FLOOR, "base_overflow")
    if base > BASE_MAX:
        raise UnitsError("base_overflow", f"base {base} exceeds uint48")
    return base


def scale_price(meta: MarketMeta, px: Decimal, side: Side, role: PriceRole) -> int:
    _positive(px, "price")
    scaled = _scale(px, meta.price_decimals, _ROUNDING[(side, role)], "price_overflow")
    if scaled < 1:
        raise UnitsError("price_zero", f"{px} is below one tick")
    if scaled > PRICE_MAX:
        raise UnitsError("price_overflow", f"price {scaled} exceeds uint32")
    return scaled


def scale_order(
    meta: MarketMeta,
    *,
    size: Decimal,
    side: Side,
    price: Decimal,
    order_type: OrderType,
    trigger_price: Decimal | None = None,
) -> ScaledOrder:
    is_trigger = order_type in ("stop_loss", "take_profit")
    if is_trigger != (trigger_price is not None):
        raise UnitsError("trigger_mismatch", f"{order_type} order with trigger_price={trigger_price}")
    base = scale_size(meta, size)
    price_int = scale_price(meta, price, side, "limit")
    trigger_int = scale_price(meta, trigger_price, side, order_type) if is_trigger else None
    min_base = int(_EXACT.scaleb(meta.min_base_amount, meta.size_decimals).to_integral_value(ROUND_CEILING))
    if base < min_base:
        raise UnitsError("below_min_base", f"base {base} is below the venue minimum {min_base}")
    notional = _EXACT.scaleb(Decimal(base) * Decimal(price_int), -(meta.size_decimals + meta.price_decimals))
    if notional < meta.min_quote_amount:
        raise UnitsError("below_min_quote", f"notional {notional} is below {meta.min_quote_amount}")
    return ScaledOrder(base_amount=base, price=price_int, trigger_price=trigger_int, notional=notional)
