from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, Field, model_validator

from desk.config import Limits, Network, Strict
from desk.exec.units import MarketMeta, OrderType, Side, UnitsError, scale_order

OrderClass = Literal["opening", "reduce_only", "protective"]
Tif = Literal["ioc", "gtt", "post_only"]
TRIGGER_TYPES = ("stop_loss", "take_profit")
BPS = Decimal(10_000)
ZERO = Decimal(0)

Amount = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
Signed = Annotated[Decimal, Field(allow_inf_nan=False)]
NonNegative = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]

_TOKEN = object()


def _d(value: float | Decimal) -> Decimal:
    return Decimal(str(value))


def _s(value: Decimal) -> str:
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
        if self.order_class == "protective" and self.order_type not in TRIGGER_TYPES:
            raise ValueError("protective orders must be stop_loss or take_profit trigger orders")
        return self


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
    source: Literal["ui", "chat_card", "cli"]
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
class GateResult:
    order: OrderRequest
    checks: tuple[CheckResult, ...]
    requires_approval: bool

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.checks if not c.passed)

    @property
    def network(self) -> Network:
        return self.order.network

    @property
    def order_class(self) -> OrderClass:
        return self.order.order_class

    def checks_json(self) -> list[dict]:
        return [
            {
                "name": c.name,
                "passed": c.passed,
                "observed": c.observed,
                "limit": c.limit,
                "message": c.message,
                "skipped": c.skipped,
            }
            for c in self.checks
        ]


class GateRejected(Exception):
    def __init__(self, failed: tuple[str, ...]) -> None:
        super().__init__(f"gate rejected: {', '.join(failed)}")
        self.failed = failed


class ApprovalRequired(Exception):
    pass


class ApprovalInvalid(ValueError):
    pass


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
        return f"a {order.side} would increase the {order.symbol} position of {_s(position_base)}"
    if order.size > abs(position_base):
        return f"size {_s(order.size)} exceeds the {order.symbol} position of {_s(abs(position_base))}"
    return None


def _exposure(order: OrderRequest, ctx: GateContext) -> Exposure:
    symbols = {p.symbol for p in ctx.positions} | {o.symbol for o in ctx.open_orders} | {order.symbol}
    pre_total = post_total = symbol_pre = symbol_post = ZERO
    missing: list[str] = []
    for symbol in sorted(symbols):
        held = ctx.position_base(symbol)
        buys = sum(
            (o.size for o in ctx.open_orders if o.symbol == symbol and o.side == "buy" and not o.reduce_only),
            ZERO,
        )
        sells = sum(
            (
                o.size
                for o in ctx.open_orders
                if o.symbol == symbol and o.side == "sell" and not o.reduce_only
            ),
            ZERO,
        )
        settled = held
        if symbol == order.symbol:
            if order.reduce_only:
                settled += order.size if order.side == "buy" else -order.size
            elif order.side == "buy":
                buys += order.size
            else:
                sells += order.size
        worst = max(abs(settled + buys), abs(settled - sells))
        mark = ctx.marks.get(symbol)
        if mark is None:
            if held or worst:
                missing.append(symbol)
            continue
        pre, post = abs(held) * mark, worst * mark
        pre_total += pre
        post_total += post
        if symbol == order.symbol:
            symbol_pre, symbol_post = pre, post
    return Exposure(symbol_pre, symbol_post, pre_total, post_total, tuple(missing))


def _within(post: Decimal, limit: Decimal, pre: Decimal) -> bool:
    return post <= limit or post <= pre


def _no_mark(order: OrderRequest) -> Outcome:
    return Outcome(False, "none", "a mark", f"no target-network mark for {order.symbol}")


def _kill_switch(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    return Outcome(
        not ctx.killed,
        str(ctx.killed).lower(),
        "false",
        "kill switch is engaged" if ctx.killed else "kill switch is not engaged",
    )


def _network_unlocked(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    return Outcome(
        not ctx.locked,
        "locked" if ctx.locked else "unlocked",
        "unlocked",
        f"{ctx.network} is {'locked' if ctx.locked else 'unlocked'}",
    )


def _symbol_allowlist(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    allowed = ctx.limits.symbol_allowlist
    ok = order.symbol in allowed
    return Outcome(
        ok,
        order.symbol,
        ",".join(allowed),
        f"{order.symbol} is {'' if ok else 'not '}allowed on {ctx.network}",
    )


def _max_order_notional(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    cap = ctx.limits.chop_size_cap
    chop_high = ctx.chop_score is None or ctx.chop_score > cap.threshold
    limit = _d(ctx.limits.max_order_notional_usd) * (_d(cap.multiplier) if chop_high else 1)
    mark = ctx.marks.get(order.symbol)
    reference = max(p for p in (order.price, order.trigger_price, mark) if p is not None)
    notional = order.size * reference
    why = "chop score unknown, size cap applied" if ctx.chop_score is None else f"chop score {ctx.chop_score}"
    cap_note = f" ({why}, cap x{cap.multiplier})" if chop_high else ""
    return Outcome(
        notional <= limit,
        _s(notional),
        _s(limit),
        f"order notional {_s(notional)} at {_s(reference)} against limit {_s(limit)}{cap_note}",
    )


def _max_position_per_symbol(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = _d(ctx.limits.max_position_usd_per_symbol)
    if order.symbol in ex.missing:
        return _no_mark(order)
    ok = _within(ex.symbol_post, limit, ex.symbol_pre)
    return Outcome(
        ok,
        _s(ex.symbol_post),
        _s(limit),
        f"post-trade {order.symbol} position {_s(ex.symbol_post)} against limit {_s(limit)}",
    )


def _max_total_exposure(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = _d(ctx.limits.max_total_exposure_usd)
    if ex.missing:
        return Outcome(False, "unknown", _s(limit), f"no mark to value exposure in {', '.join(ex.missing)}")
    ok = _within(ex.total_post, limit, ex.total_pre)
    return Outcome(
        ok,
        _s(ex.total_post),
        _s(limit),
        f"post-trade total exposure {_s(ex.total_post)} against limit {_s(limit)}",
    )


def _max_leverage(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = _d(ctx.limits.max_leverage)
    if ex.missing:
        return Outcome(False, "unknown", _s(limit), f"no mark to value exposure in {', '.join(ex.missing)}")
    if ctx.equity <= 0:
        return Outcome(False, "unknown", _s(limit), f"equity {_s(ctx.equity)} is not positive")
    effective = ex.total_post / ctx.equity
    before = ex.total_pre / ctx.equity
    ok = order.leverage <= limit and _within(effective, limit, before)
    return Outcome(
        ok,
        _s(effective),
        _s(limit),
        f"effective post-trade leverage {effective:.4f}, requested {_s(order.leverage)}, limit {_s(limit)}",
    )


def _max_daily_loss(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = _d(ctx.limits.max_daily_loss_usd)
    loss = -ctx.daily_pnl
    return Outcome(loss < limit, _s(loss), _s(limit), f"loss today {_s(loss)} against limit {_s(limit)}")


def _price_band(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    band = _d(ctx.limits.price_band_bps)
    mark = ctx.marks.get(order.symbol)
    if mark is None:
        return _no_mark(order)
    anchors = {"mark": mark}
    if order.trigger_price is not None:
        anchors["trigger"] = order.trigger_price
    deviations = {name: abs(order.price / anchor - 1) * BPS for name, anchor in anchors.items()}
    worst = max(deviations.values())
    detail = ", ".join(f"{d:.2f} bps from {name} {_s(anchors[name])}" for name, d in deviations.items())
    return Outcome(
        worst <= band, f"{worst:.2f}", _s(band), f"price {_s(order.price)} is {detail}, band {_s(band)}"
    )


def _rebase_sanity(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    max_bps = _d(ctx.limits.rebase_max_bps)
    max_age = _d(ctx.limits.ref_mark_max_age_s)
    mark, ref = ctx.marks.get(order.symbol), ctx.ref_marks.get(order.symbol)
    if mark is None or ref is None:
        return Outcome(False, "none", _s(max_bps), f"no target and reference marks for {order.symbol}")
    if ctx.ref_mark_age_s is None:
        return Outcome(False, "none", _s(max_age), "reference mark age is unknown")
    deviation = abs(mark / ref - 1) * BPS
    ok = deviation <= max_bps and ctx.ref_mark_age_s <= max_age
    return Outcome(
        ok,
        f"{deviation:.2f} bps, ref mark {_s(ctx.ref_mark_age_s)}s old",
        f"{_s(max_bps)} bps, {_s(max_age)}s",
        f"target mark {_s(mark)} is {deviation:.2f} bps from reference mark {_s(ref)} (max {_s(max_bps)}), "
        f"reference mark {_s(ctx.ref_mark_age_s)}s old (max {_s(max_age)}s)",
    )


def _stale_data(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = _d(ctx.limits.stale_mark_s)
    if ctx.marks.get(order.symbol) is None or ctx.mark_age_s is None:
        return Outcome(False, "none", _s(limit), f"no fresh target mark for {order.symbol}")
    return Outcome(
        ctx.mark_age_s <= limit,
        _s(ctx.mark_age_s),
        _s(limit),
        f"target mark is {_s(ctx.mark_age_s)}s old, limit {_s(limit)}s",
    )


def _stop_required(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    has = order.stop_loss is not None
    return Outcome(
        has,
        _s(order.stop_loss) if has else "none",
        "a stop-loss",
        "opening order carries a stop-loss" if has else "opening order has no stop-loss",
    )


def _stop_side(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    is_trigger = order.order_type in TRIGGER_TYPES
    if order.stop_loss is None and not is_trigger:
        return Outcome(True, "-", "-", "no stop to check")
    mark = ctx.marks.get(order.symbol)
    if mark is None:
        return _no_mark(order)
    buy = order.side == "buy"
    problems: list[str] = []
    if order.stop_loss is not None:
        bound = min(order.price, mark) if buy else max(order.price, mark)
        if not (order.stop_loss < bound if buy else order.stop_loss > bound):
            problems.append(
                f"stop-loss {_s(order.stop_loss)} must be {'below' if buy else 'above'} {_s(bound)}"
            )
    if is_trigger and order.trigger_price is not None:
        falls = (order.order_type == "stop_loss") == (not buy)
        if not (order.trigger_price < mark if falls else order.trigger_price > mark):
            problems.append(
                f"{order.order_type} trigger {_s(order.trigger_price)} must be "
                f"{'below' if falls else 'above'} mark {_s(mark)}"
            )
    observed = _s(order.trigger_price if order.trigger_price is not None else order.stop_loss)
    return Outcome(
        not problems, observed, f"mark {_s(mark)}", "; ".join(problems) or "stop is on the correct side"
    )


def _venue_rules(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    meta = ctx.markets.get(order.symbol)
    if meta is None:
        return Outcome(False, "none", "market meta", f"no venue meta for {order.symbol}")
    try:
        scaled = scale_order(
            meta,
            size=order.size,
            side=order.side,
            price=order.price,
            order_type=order.order_type,
            trigger_price=order.trigger_price,
        )
    except UnitsError as err:
        return Outcome(False, "invalid", "venue rules", str(err))
    floor = _d(ctx.limits.min_notional_usd) if order.order_class == "opening" else ZERO
    ok = scaled.notional >= floor
    return Outcome(
        ok,
        _s(scaled.notional),
        _s(max(floor, meta.min_quote_amount)),
        f"after scaling: base {scaled.base_amount}, price {scaled.price}, "
        f"notional {_s(scaled.notional)}, minimum {_s(floor)}",
    )


def _mode(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    ok = not (ctx.force_approval and ctx.mode != "approval")
    return Outcome(
        ok,
        ctx.mode,
        "approval" if ctx.force_approval else "approval or auto",
        f"{ctx.network} requires approval mode, desk is in {ctx.mode} mode"
        if not ok
        else f"desk is in {ctx.mode} mode",
    )


def _reduce_only_valid(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    if order.order_class == "opening":
        return Outcome(True, "-", "-", "opening order")
    held = ctx.position_base(order.symbol)
    problem = reduce_only_violation(order, held)
    return Outcome(
        problem is None, _s(order.size), _s(abs(held)), problem or "reduces the position without exceeding it"
    )


Check = Callable[[OrderRequest, GateContext, Exposure], Outcome]

CHECKS: tuple[tuple[str, Check], ...] = (
    ("kill_switch", _kill_switch),
    ("network_unlocked", _network_unlocked),
    ("symbol_allowlist", _symbol_allowlist),
    ("max_order_notional", _max_order_notional),
    ("max_position_per_symbol", _max_position_per_symbol),
    ("max_total_exposure", _max_total_exposure),
    ("max_leverage", _max_leverage),
    ("max_daily_loss", _max_daily_loss),
    ("price_band", _price_band),
    ("rebase_sanity", _rebase_sanity),
    ("stale_data", _stale_data),
    ("stop_required", _stop_required),
    ("stop_side", _stop_side),
    ("venue_rules", _venue_rules),
    ("mode", _mode),
    ("reduce_only_valid", _reduce_only_valid),
)

_ALWAYS = frozenset({"reduce_only_valid", "venue_rules", "stop_side", "price_band"})
SKIPPED: dict[OrderClass, frozenset[str]] = {
    "opening": frozenset(),
    "reduce_only": frozenset({"stop_required", "rebase_sanity", "max_daily_loss"}),
    "protective": frozenset(name for name, _ in CHECKS) - _ALWAYS,
}


def check(order: OrderRequest, ctx: GateContext) -> GateResult:
    if order.network != ctx.network:
        raise ValueError(f"network mismatch: order is for {order.network} but the context is {ctx.network}")
    meta = ctx.markets.get(order.symbol)
    if meta is not None and meta.symbol != order.symbol:
        raise ValueError(f"meta for {meta.symbol} was supplied under {order.symbol}")
    exposure = _exposure(order, ctx)
    skipped = SKIPPED[order.order_class]
    results: list[CheckResult] = []
    for name, fn in CHECKS:
        if name in skipped:
            results.append(
                CheckResult(
                    name, True, "-", "-", f"not applicable to {order.order_class} orders", skipped=True
                )
            )
            continue
        out = fn(order, ctx, exposure)
        results.append(CheckResult(name, out.passed, out.observed, out.limit, out.message))
    requires_approval = order.order_class != "protective" and (ctx.force_approval or ctx.mode == "approval")
    return GateResult(order=order, checks=tuple(results), requires_approval=requires_approval)


async def record(
    conn: AsyncConnection, result: GateResult, *, subject_type: str, subject_id: str, actor: str
) -> int:
    async with conn.transaction():
        cursor = await conn.execute(
            "insert into desk.gate_audit "
            "(network, subject_type, subject_id, order_class, passed, checks, actor) "
            "values (%s, %s, %s, %s, %s, %s, %s) returning id",
            (
                result.network,
                subject_type,
                subject_id,
                result.order_class,
                result.passed,
                Jsonb(result.checks_json()),
                actor,
            ),
        )
        row = await cursor.fetchone()
    return int(row["id"])


def _aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("now must carry a timezone")


class _Issued:
    __slots__ = ("order", "audit_id", "issued_at", "expires_at")

    def __init__(
        self, *, _token: object, order: OrderRequest, audit_id: int, issued_at: datetime, ttl_s: int
    ) -> None:
        if _token is not _TOKEN:
            raise TypeError(f"{type(self).__name__} can only be issued by the gate")
        object.__setattr__(self, "order", order)
        object.__setattr__(self, "audit_id", audit_id)
        object.__setattr__(self, "issued_at", issued_at)
        object.__setattr__(self, "expires_at", issued_at + timedelta(seconds=ttl_s))

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def is_fresh(self, now: datetime) -> bool:
        _aware(now)
        return now < self.expires_at


class ApprovedOrder(_Issued):
    __slots__ = ("approval",)

    def __init__(
        self,
        *,
        _token: object,
        order: OrderRequest,
        audit_id: int,
        issued_at: datetime,
        ttl_s: int,
        approval: Approval | None,
    ) -> None:
        super().__init__(_token=_token, order=order, audit_id=audit_id, issued_at=issued_at, ttl_s=ttl_s)
        object.__setattr__(self, "approval", approval)


class ProtectiveOrder(_Issued):
    __slots__ = ("actor",)

    def __init__(
        self,
        *,
        _token: object,
        order: OrderRequest,
        audit_id: int,
        issued_at: datetime,
        ttl_s: int,
        actor: str,
    ) -> None:
        super().__init__(_token=_token, order=order, audit_id=audit_id, issued_at=issued_at, ttl_s=ttl_s)
        object.__setattr__(self, "actor", actor)

    @classmethod
    def build(
        cls,
        result: GateResult,
        order: OrderRequest,
        ctx: GateContext,
        audit_id: int,
        actor: str,
        now: datetime,
    ) -> "ProtectiveOrder":
        if order.order_class != "protective":
            raise ValueError("only protective orders are built here")
        if not actor.strip():
            raise ValueError("a protective order needs an actor")
        _verified(result, order, ctx, audit_id, now)
        violation = reduce_only_violation(order, ctx.position_base(order.symbol))
        if violation:
            raise GateRejected(("reduce_only_valid",))
        return cls(
            _token=_TOKEN,
            order=order,
            audit_id=audit_id,
            issued_at=now,
            ttl_s=ctx.limits.approved_order_ttl_s,
            actor=actor,
        )


def _verified(
    result: GateResult, order: OrderRequest, ctx: GateContext, audit_id: int, now: datetime
) -> None:
    _aware(now)
    if result.order != order:
        raise ValueError("the gate result belongs to another order")
    if audit_id <= 0:
        raise ValueError("audit_id must reference a recorded gate decision")
    fresh = check(order, ctx)
    if fresh != result:
        raise GateRejected(fresh.failed or ("result_mismatch",))
    if not fresh.passed:
        raise GateRejected(fresh.failed)


def _approval_is_valid(approval: Approval, audit_id: int, ctx: GateContext, now: datetime) -> None:
    if approval.audit_id != audit_id:
        raise ApprovalInvalid("approval was given for another gate decision")
    if approval.approved_at > now:
        raise ApprovalInvalid("approval is dated in the future")
    if now - approval.approved_at > timedelta(seconds=ctx.approval_max_age_s):
        raise ApprovalInvalid(f"approval is stale: older than {ctx.approval_max_age_s}s")


def approve(
    result: GateResult,
    order: OrderRequest,
    ctx: GateContext,
    audit_id: int,
    now: datetime,
    approval: Approval | None = None,
) -> ApprovedOrder:
    if order.order_class == "protective":
        raise ValueError("protective orders are issued by ProtectiveOrder.build")
    _verified(result, order, ctx, audit_id, now)
    if result.requires_approval and approval is None:
        raise ApprovalRequired(f"{ctx.network} orders need a recorded approval")
    if approval is not None:
        _approval_is_valid(approval, audit_id, ctx, now)
    return ApprovedOrder(
        _token=_TOKEN,
        order=order,
        audit_id=audit_id,
        issued_at=now,
        ttl_s=ctx.limits.approved_order_ttl_s,
        approval=approval,
    )
