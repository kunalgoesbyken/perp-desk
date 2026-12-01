from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from desk.agents.intent import OrderIntent
from desk.config import ScoringConfig
from desk.exec.units import Side

BPS = Decimal(10_000)
ZERO = Decimal(0)
HOUR = timedelta(hours=1)

Status = Literal["scored", "not_filled", "no_data"]


@dataclass(frozen=True)
class Candle:
    open_time: datetime
    close_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True)
class Plan:
    side: Side
    order_type: Literal["market", "limit"]
    tif: Literal["ioc", "gtt", "post_only"]
    limit_price: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None


@dataclass(frozen=True)
class Outcome:
    status: Status
    filled: bool
    net_bps: Decimal | None
    hit: bool | None
    details: dict[str, str]


def _no_data(reason: str) -> Outcome:
    return Outcome("no_data", False, None, None, {"reason": reason})


def _window(decided_at: datetime, candles: Sequence[Candle], horizon_end: datetime) -> list[Candle] | str:
    window = sorted(
        (c for c in candles if c.open_time >= decided_at and c.close_time <= horizon_end),
        key=lambda c: c.open_time,
    )
    if not window:
        return "no_candles"
    first = window[0]
    if first.open_time - decided_at >= first.close_time - first.open_time:
        return "gap"
    if any(a.close_time != b.open_time for a, b in zip(window, window[1:], strict=False)):
        return "gap"
    last = window[-1]
    reaches = last.close_time == horizon_end or any(c.open_time >= last.close_time for c in candles)
    return window if reaches else "horizon_not_covered"


def _touches(side: Side, candle: Candle, level: Decimal, favourable: bool) -> bool:
    long = side == "buy"
    if long == favourable:
        return candle.high >= level
    return candle.low <= level


def _settlements(entry_ts: datetime, exit_ts: datetime) -> list[datetime]:
    first = entry_ts.replace(minute=0, second=0, microsecond=0) + HOUR
    out = []
    while first <= exit_ts:
        out.append(first)
        first += HOUR
    return out


def _simulate(
    plan: Plan,
    decided_at: datetime,
    candles: Sequence[Candle],
    funding: Sequence[tuple[datetime, Decimal]],
    spread_bps: Decimal,
    cfg: ScoringConfig,
) -> Outcome:
    if decided_at.tzinfo is None:
        raise ValueError("decided_at must carry a timezone")
    window = _window(decided_at, candles, decided_at + timedelta(hours=cfg.horizon_h))
    if isinstance(window, str):
        return _no_data(window)

    direction = 1 if plan.side == "buy" else -1
    half = spread_bps / 2 / BPS
    entry_index = 0
    if plan.order_type == "market":
        entry_px = window[0].open * (1 + direction * half)
        entry_fee = cfg.fee_bps.taker
    else:
        assert plan.limit_price is not None
        reachable = window[:1] if plan.tif == "ioc" else window
        found = next(
            (i for i, c in enumerate(reachable) if _touches(plan.side, c, plan.limit_price, False)),
            None,
        )
        if found is None:
            return Outcome("not_filled", False, None, None, {})
        entry_index, entry_px, entry_fee = found, plan.limit_price, cfg.fee_bps.maker

    exit_ref, exit_candle, reason = window[-1].close, window[-1], "horizon"
    exit_fee, exit_taker = cfg.fee_bps.taker, True
    for i in range(entry_index, len(window)):
        candle = window[i]
        if plan.stop_loss is not None and _touches(plan.side, candle, plan.stop_loss, False):
            exit_ref, exit_candle, reason = plan.stop_loss, candle, "stop_loss"
            break
        if plan.take_profit is not None and _touches(plan.side, candle, plan.take_profit, True):
            exit_ref, exit_candle, reason = plan.take_profit, candle, "take_profit"
            exit_fee, exit_taker = cfg.fee_bps.maker, False
            break
    exit_px = exit_ref * (1 - direction * half) if exit_taker else exit_ref

    entry_ts = window[entry_index].open_time
    exit_ts = exit_candle.close_time
    rates = dict(funding)
    owed = [rates.get(t) for t in _settlements(entry_ts, exit_ts)]
    if any(rate is None for rate in owed):
        return _no_data("funding")
    funding_bps = direction * sum(owed, ZERO) * BPS

    gross = direction * (exit_px - entry_px) / entry_px * BPS
    net = gross - entry_fee - exit_fee - funding_bps
    return Outcome(
        "scored",
        True,
        net,
        net > 0,
        {
            "entry_px": str(entry_px),
            "exit_px": str(exit_px),
            "exit_reason": reason,
            "entry_ts": entry_ts.isoformat(),
            "exit_ts": exit_ts.isoformat(),
            "gross_bps": str(gross),
            "fee_bps": str(entry_fee + exit_fee),
            "funding_bps": str(funding_bps),
        },
    )


def score_intent(
    intent: OrderIntent,
    decided_at: datetime,
    candles: Sequence[Candle],
    funding: Sequence[tuple[datetime, Decimal]],
    spread_bps: Decimal,
    cfg: ScoringConfig,
) -> Outcome:
    plan = Plan(
        side=intent.side,
        order_type=intent.order_type,
        tif=intent.tif,
        limit_price=intent.limit_price if intent.order_type == "limit" else None,
        stop_loss=intent.stop_loss,
        take_profit=intent.take_profit,
    )
    return _simulate(plan, decided_at, candles, funding, spread_bps, cfg)


def score_no_trade(
    decided_at: datetime,
    candles: Sequence[Candle],
    funding: Sequence[tuple[datetime, Decimal]],
    spread_bps: Decimal,
    cfg: ScoringConfig,
) -> Outcome:
    results = {
        side: _simulate(Plan(side, "market", "ioc"), decided_at, candles, funding, spread_bps, cfg)
        for side in ("buy", "sell")
    }
    unscored = next((r for r in results.values() if r.status != "scored"), None)
    if unscored is not None:
        return unscored
    nets = {side: r.net_bps for side, r in results.items()}
    best_side = max(nets, key=lambda s: nets[s])
    best = nets[best_side]
    return Outcome(
        "scored",
        False,
        best,
        best < cfg.no_trade_threshold_bps,
        {
            "best_side": best_side,
            "long_net_bps": str(nets["buy"]),
            "short_net_bps": str(nets["sell"]),
            "threshold_bps": str(cfg.no_trade_threshold_bps),
        },
    )
