from collections.abc import Callable
from decimal import Decimal

from desk.exec.units import BPS, Side, UnitsError
from desk.risk.models import (
    TRIGGER_TYPES,
    ZERO,
    Exposure,
    GateContext,
    OrderClass,
    OrderRequest,
    Outcome,
    fmt,
    reduce_only_violation,
)
from desk.util import dec


def _resting(ctx: GateContext, symbol: str, side: Side) -> Decimal:
    return sum(
        (o.size for o in ctx.open_orders if o.symbol == symbol and o.side == side and not o.reduce_only),
        ZERO,
    )


def measure_exposure(order: OrderRequest, ctx: GateContext) -> Exposure:
    symbols = {p.symbol for p in ctx.positions} | {o.symbol for o in ctx.open_orders} | {order.symbol}
    pre_total = post_total = symbol_pre = symbol_post = ZERO
    missing: list[str] = []
    for symbol in sorted(symbols):
        held = ctx.position_base(symbol)
        buys, sells = _resting(ctx, symbol, "buy"), _resting(ctx, symbol, "sell")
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


def _unvalued(ex: Exposure, limit: Decimal) -> Outcome:
    return Outcome(False, "unknown", fmt(limit), f"no mark to value exposure in {', '.join(ex.missing)}")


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
    limit = dec(ctx.limits.max_order_notional_usd) * (dec(cap.multiplier) if chop_high else 1)
    mark = ctx.marks.get(order.symbol)
    reference = max(p for p in (order.price, order.trigger_price, mark) if p is not None)
    notional = order.size * reference
    why = "chop score unknown, size cap applied" if ctx.chop_score is None else f"chop score {ctx.chop_score}"
    cap_note = f" ({why}, cap x{cap.multiplier})" if chop_high else ""
    return Outcome(
        notional <= limit,
        fmt(notional),
        fmt(limit),
        f"order notional {fmt(notional)} at {fmt(reference)} against limit {fmt(limit)}{cap_note}",
    )


def _max_position_per_symbol(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = dec(ctx.limits.max_position_usd_per_symbol)
    if order.symbol in ex.missing:
        return _no_mark(order)
    ok = _within(ex.symbol_post, limit, ex.symbol_pre)
    return Outcome(
        ok,
        fmt(ex.symbol_post),
        fmt(limit),
        f"post-trade {order.symbol} position {fmt(ex.symbol_post)} against limit {fmt(limit)}",
    )


def _max_total_exposure(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = dec(ctx.limits.max_total_exposure_usd)
    if ex.missing:
        return _unvalued(ex, limit)
    ok = _within(ex.total_post, limit, ex.total_pre)
    return Outcome(
        ok,
        fmt(ex.total_post),
        fmt(limit),
        f"post-trade total exposure {fmt(ex.total_post)} against limit {fmt(limit)}",
    )


def _max_leverage(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = dec(ctx.limits.max_leverage)
    if ex.missing:
        return _unvalued(ex, limit)
    if ctx.equity <= 0:
        return Outcome(False, "unknown", fmt(limit), f"equity {fmt(ctx.equity)} is not positive")
    effective = ex.total_post / ctx.equity
    before = ex.total_pre / ctx.equity
    ok = order.leverage <= limit and _within(effective, limit, before)
    return Outcome(
        ok,
        fmt(effective),
        fmt(limit),
        f"effective post-trade leverage {effective:.4f}, requested {fmt(order.leverage)}, limit {fmt(limit)}",
    )


def _max_daily_loss(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = dec(ctx.limits.max_daily_loss_usd)
    loss = -ctx.daily_pnl
    return Outcome(loss < limit, fmt(loss), fmt(limit), f"loss today {fmt(loss)} against limit {fmt(limit)}")


def _bps(price: Decimal, anchor: Decimal) -> Decimal:
    return abs(price / anchor - 1) * BPS


def _expected_fill(order: OrderRequest, mark: Decimal) -> Decimal:
    return min(order.price, mark) if order.side == "buy" else max(order.price, mark)


def _declared_levels(order: OrderRequest) -> tuple[tuple[str, Decimal], ...]:
    levels = (("stop-loss", order.stop_loss), ("take-profit", order.take_profit))
    return tuple((name, px) for name, px in levels if px is not None)


def _price_band(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    band = dec(ctx.limits.price_band_bps)
    trigger_band = dec(ctx.limits.trigger_band_bps)
    mark = ctx.marks.get(order.symbol)
    if mark is None:
        return _no_mark(order)
    trigger = order.trigger_price
    anchor, reference = ("mark", mark) if trigger is None else ("trigger", trigger)
    off = _bps(order.price, reference)
    parts = [(off, band, f"price {fmt(order.price)} is {off:.2f} bps from {anchor} {fmt(reference)}")]
    if trigger is not None:
        reach = _bps(trigger, mark)
        parts.append((reach, trigger_band, f"trigger is {reach:.2f} bps from mark {fmt(mark)}"))
    fill = _expected_fill(order, mark)
    for name, px in _declared_levels(order):
        reach = _bps(px, fill)
        parts.append(
            (reach, trigger_band, f"{name} {fmt(px)} is {reach:.2f} bps from expected fill {fmt(fill)}")
        )
    return Outcome(
        all(value <= limit for value, limit, _ in parts),
        ", ".join(f"{value:.2f}" for value, _, _ in parts),
        ", ".join(fmt(limit) for _, limit, _ in parts),
        "; ".join(f"{message}, band {fmt(limit)}" for _, limit, message in parts),
    )


def _rebase_sanity(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    max_bps = dec(ctx.limits.rebase_max_bps)
    max_age = dec(ctx.limits.ref_mark_max_age_s)
    mark, ref = ctx.marks.get(order.symbol), ctx.ref_marks.get(order.symbol)
    if mark is None or ref is None:
        return Outcome(False, "none", fmt(max_bps), f"no target and reference marks for {order.symbol}")
    if ctx.ref_mark_age_s is None:
        return Outcome(False, "none", fmt(max_age), "reference mark age is unknown")
    deviation = _bps(mark, ref)
    ok = deviation <= max_bps and ctx.ref_mark_age_s <= max_age
    return Outcome(
        ok,
        f"{deviation:.2f} bps, ref mark {fmt(ctx.ref_mark_age_s)}s old",
        f"{fmt(max_bps)} bps, {fmt(max_age)}s",
        f"target mark {fmt(mark)} is {deviation:.2f} bps from reference mark {fmt(ref)} "
        f"(max {fmt(max_bps)}), "
        f"reference mark {fmt(ctx.ref_mark_age_s)}s old (max {fmt(max_age)}s)",
    )


def _stale_data(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    limit = dec(ctx.limits.stale_mark_s)
    if ctx.marks.get(order.symbol) is None or ctx.mark_age_s is None:
        return Outcome(False, "none", fmt(limit), f"no fresh target mark for {order.symbol}")
    return Outcome(
        ctx.mark_age_s <= limit,
        fmt(ctx.mark_age_s),
        fmt(limit),
        f"target mark is {fmt(ctx.mark_age_s)}s old, limit {fmt(limit)}s",
    )


def _stop_required(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    has = order.stop_loss is not None
    return Outcome(
        has,
        fmt(order.stop_loss) if has else "none",
        "a stop-loss",
        "opening order carries a stop-loss" if has else "opening order has no stop-loss",
    )


def _stop_side(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    is_trigger = order.order_type in TRIGGER_TYPES
    if not _declared_levels(order) and not is_trigger:
        return Outcome(True, "-", "-", "no stop to check")
    mark = ctx.marks.get(order.symbol)
    if mark is None:
        return _no_mark(order)
    buy = order.side == "buy"
    problems: list[str] = []
    bound = _expected_fill(order, mark)
    if order.stop_loss is not None and not (order.stop_loss < bound if buy else order.stop_loss > bound):
        problems.append(
            f"stop-loss {fmt(order.stop_loss)} must be {'below' if buy else 'above'} {fmt(bound)}"
        )
    if order.take_profit is not None and not (
        order.take_profit > bound if buy else order.take_profit < bound
    ):
        problems.append(
            f"take-profit {fmt(order.take_profit)} must be {'above' if buy else 'below'} {fmt(bound)}"
        )
    if is_trigger and order.trigger_price is not None:
        falls = (order.order_type == "stop_loss") == (not buy)
        if not (order.trigger_price < mark if falls else order.trigger_price > mark):
            problems.append(
                f"{order.order_type} trigger {fmt(order.trigger_price)} must be "
                f"{'below' if falls else 'above'} mark {fmt(mark)}"
            )
    observed = fmt(
        next(px for px in (order.trigger_price, order.stop_loss, order.take_profit) if px is not None)
    )
    return Outcome(
        not problems, observed, f"mark {fmt(mark)}", "; ".join(problems) or "stop is on the correct side"
    )


def _venue_rules(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    meta = ctx.markets.get(order.symbol)
    if meta is None:
        return Outcome(False, "none", "market meta", f"no venue meta for {order.symbol}")
    try:
        scaled = order.scaled(meta)
    except UnitsError as err:
        return Outcome(False, "invalid", "venue rules", str(err))
    floor = dec(ctx.limits.min_notional_usd) if order.order_class == "opening" else ZERO
    ok = scaled.notional >= floor
    return Outcome(
        ok,
        fmt(scaled.notional),
        fmt(max(floor, meta.min_quote_amount)),
        f"after scaling: base {scaled.base_amount}, price {scaled.price}, "
        f"notional {fmt(scaled.notional)}, minimum {fmt(floor)}",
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
        problem is None,
        fmt(order.size),
        fmt(abs(held)),
        problem or "reduces the position without exceeding it",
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
