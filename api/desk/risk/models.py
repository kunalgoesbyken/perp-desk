from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from desk.config import Limits, Network, Strict
from desk.exec.units import MarketMeta, OrderType, ScaledOrder, Side, scale_order

OrderClass = Literal["opening", "reduce_only", "protective"]
Tif = Literal["ioc", "gtt", "post_only"]
ApprovalSource = Literal["ui", "chat_card", "cli"]
TRIGGER_TYPES = ("stop_loss", "take_profit")
PROTECTIVE_TYPES = (*TRIGGER_TYPES, "market")
ZERO = Decimal(0)

Amount = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
Signed = Annotated[Decimal, Field(allow_inf_nan=False)]
NonNegative = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


def dec(value: float | Decimal) -> Decimal:
    return Decimal(str(value))


def fmt(value: Decimal) -> str:
    return format(value, "f")


class OrderRequest(Strict):
    network: Network
    symbol: str = Field(min_length=1)
    side: Side
    order_class: OrderClass
    order_type: OrderType
    tif: Tif
    size: Amount
    price: Amount
    trigger_price: Amount | None = None
    reduce_only: bool
    leverage: Amount
    stop_loss: Amount | None = None

    @model_validator(mode="after")
    def class_and_trigger_are_consistent(self) -> Self:
        if self.reduce_only != (self.order_class != "opening"):
            raise ValueError(
                f"{self.order_class} orders must have reduce_only={self.order_class != 'opening'}"
            )
        if (self.order_type in TRIGGER_TYPES) != (self.trigger_price is not None):
            raise ValueError(
                "trigger_price is required for stop_loss and take_profit orders and only for them"
            )
        if self.order_class == "protective" and (
            self.order_type not in PROTECTIVE_TYPES or self.tif != "ioc"
        ):
            raise ValueError(
                "protective orders must be immediate-or-cancel stop_loss, take_profit or market orders"
            )
        return self

    def scaled(self, meta: MarketMeta) -> ScaledOrder:
        return scale_order(
            meta,
            size=self.size,
            side=self.side,
            price=self.price,
            order_type=self.order_type,
            trigger_price=self.trigger_price,
        )


class Position(Strict):
    symbol: str
    base: Signed


class OpenOrder(Strict):
    symbol: str
    side: Side
    size: Amount
    reduce_only: bool


class Approval(Strict):
    actor: str = Field(min_length=1)
    source: ApprovalSource
    approved_at: AwareDatetime
    audit_id: int = Field(gt=0)


class GateContext(Strict):
    network: Network
    limits: Limits
    force_approval: bool
    locked: bool
    killed: bool
    mode: Literal["approval", "auto"]
    positions: tuple[Position, ...] = ()
    open_orders: tuple[OpenOrder, ...] = ()
    marks: dict[str, Amount]
    ref_marks: dict[str, Amount]
    mark_age_s: NonNegative | None = None
    ref_mark_age_s: NonNegative | None = None
    approval_max_age_s: int = Field(gt=0)
    equity: Signed
    daily_pnl: Signed
    chop_score: int | None = None
    markets: dict[str, MarketMeta]

    @model_validator(mode="after")
    def positions_are_unique(self) -> Self:
        symbols = [p.symbol for p in self.positions]
        if len(symbols) != len(set(symbols)):
            raise ValueError("duplicate position symbols")
        return self

    def position_base(self, symbol: str) -> Decimal:
        return next((p.base for p in self.positions if p.symbol == symbol), ZERO)


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    observed: str
    limit: str
    message: str
    skipped: bool = False


@dataclass(frozen=True)
class Outcome:
    passed: bool
    observed: str
    limit: str
    message: str


@dataclass(frozen=True)
class Exposure:
    symbol_pre: Decimal
    symbol_post: Decimal
    total_pre: Decimal
    total_post: Decimal
    missing: tuple[str, ...]


def reduce_only_violation(order: OrderRequest, position_base: Decimal) -> str | None:
    if order.order_class == "opening":
        return None
    if position_base == 0:
        return f"no {order.symbol} position to reduce"
    if (order.side == "sell") != (position_base > 0):
        return f"a {order.side} would increase the {order.symbol} position of {fmt(position_base)}"
    if order.size > abs(position_base):
        return f"size {fmt(order.size)} exceeds the {order.symbol} position of {fmt(abs(position_base))}"
    return None
