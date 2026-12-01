from collections.abc import Callable
from decimal import Decimal

from desk.exec.units import UnitsError, scale_order
from desk.risk.models import (
    TRIGGER_TYPES,
    ZERO,
    Exposure,
    GateContext,
    OrderClass,
    OrderRequest,
    Outcome,
    _d,
    _s,
    reduce_only_violation,
)

BPS = Decimal(10_000)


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


def _bps(price: Decimal, anchor: Decimal) -> Decimal:
    return abs(price / anchor - 1) * BPS


def _price_band(order: OrderRequest, ctx: GateContext, ex: Exposure) -> Outcome:
    band = _d(ctx.limits.price_band_bps)
    mark = ctx.marks.get(order.symbol)
    if mark is None:
        return _no_mark(order)
    trigger = order.trigger_price
    if trigger is None:
        off = _bps(order.price, mark)
        return Outcome(
            off <= band,
            f"{off:.2f}",
            _s(band),
            f"price {_s(order.price)} is {off:.2f} bps from mark {_s(mark)}, band {_s(band)}",
        )
    trigger_band = _d(ctx.limits.trigger_band_bps)
    off, reach = _bps(order.price, trigger), _bps(trigger, mark)
    return Outcome(
        off <= band and reach <= trigger_band,
        f"{off:.2f}, {reach:.2f}",
        f"{_s(band)}, {_s(trigger_band)}",
        f"price {_s(order.price)} is {off:.2f} bps from trigger {_s(trigger)}, band {_s(band)}; "
        f"trigger is {reach:.2f} bps from mark {_s(mark)}, band {_s(trigger_band)}",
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
