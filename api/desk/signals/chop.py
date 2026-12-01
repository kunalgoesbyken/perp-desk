from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median
from typing import Literal

from desk.config import ChopConfig

Series = Sequence[tuple[datetime, Decimal]]
SIGNAL_NAME = "chop_score"

ZERO = Decimal(0)
ONE = Decimal(1)
HALF = Decimal("0.5")


@dataclass(frozen=True)
class ChopResult:
    status: Literal["ok", "insufficient_history"]
    score: int | None
    funding_pct: Decimal | None
    extreme: Decimal | None
    oi_rise: Decimal | None
    climbing: Decimal | None
    crowded_side: Literal["long", "short"] | None
    funding_coverage: Decimal
    oi_coverage: Decimal
    explain: str

    def details(self) -> dict[str, str | None]:
        def text(value: object) -> str | None:
            return None if value is None else str(value)

        return {
            "funding_pct": text(self.funding_pct),
            "extreme": text(self.extreme),
            "oi_rise": text(self.oi_rise),
            "climbing": text(self.climbing),
            "crowded_side": self.crowded_side,
            "funding_coverage": text(self.funding_coverage),
            "oi_coverage": text(self.oi_coverage),
            "explain": self.explain,
        }


def _clip(value: Decimal) -> Decimal:
    return max(ZERO, min(ONE, value))


def _window(series: Series, start: datetime, end: datetime) -> dict[datetime, Decimal]:
    return {ts: value for ts, value in sorted(series, key=lambda row: row[0]) if start < ts <= end}


def _coverage(rows: dict[datetime, Decimal], expected_hours: int) -> Decimal:
    hours = {ts.replace(minute=0, second=0, microsecond=0) for ts in rows}
    return min(ONE, Decimal(len(hours)) / Decimal(expected_hours))


def _insufficient(reason: str, funding_cov: Decimal, oi_cov: Decimal) -> ChopResult:
    return ChopResult(
        status="insufficient_history",
        score=None,
        funding_pct=None,
        extreme=None,
        oi_rise=None,
        climbing=None,
        crowded_side=None,
        funding_coverage=funding_cov,
        oi_coverage=oi_cov,
        explain=f"chop unavailable: insufficient_history ({reason})",
    )


def _percent(value: Decimal, places: str = "0.1") -> str:
    return str((value * 100).quantize(Decimal(places)))


def chop_score(funding: Series, oi_base: Series, as_of: datetime, cfg: ChopConfig) -> ChopResult:
    if as_of.tzinfo is None:
        raise ValueError("as_of must carry a timezone")
    start = as_of - timedelta(days=cfg.window_days)
    max_lag = timedelta(hours=cfg.max_lag_h)
    expected = cfg.window_days * 24
    rates = _window(funding, start, as_of)
    oi = _window(oi_base, start, as_of)
    funding_cov = _coverage(rates, expected)
    oi_cov = _coverage(oi, expected)
    if funding_cov < cfg.min_coverage or oi_cov < cfg.min_coverage:
        return _insufficient(
            f"funding coverage {_percent(funding_cov, '1')}%, oi coverage {_percent(oi_cov, '1')}%, "
            f"need {_percent(cfg.min_coverage, '1')}%",
            funding_cov,
            oi_cov,
        )
    funding_ts, oi_ts = max(rates), max(oi)
    if as_of - funding_ts > max_lag or as_of - oi_ts > max_lag:
        return _insufficient("latest funding or oi point is stale", funding_cov, oi_cov)
    target = oi_ts - timedelta(hours=cfg.oi_lookback_h)
    earlier = [ts for ts in oi if target - max_lag <= ts <= target]
    if not earlier:
        return _insufficient(f"no oi point {cfg.oi_lookback_h}h before the latest one", funding_cov, oi_cov)
    oi_then = oi[max(earlier)]
    if oi_then <= 0:
        return _insufficient(f"oi {cfg.oi_lookback_h}h ago is not positive", funding_cov, oi_cov)

    current = rates[funding_ts]
    values = list(rates.values())
    below = sum(1 for v in values if v < current)
    equal = sum(1 for v in values if v == current)
    funding_pct = Decimal(2 * below + equal) / Decimal(2 * len(values))
    extreme = _clip((abs(funding_pct - HALF) * 2 - cfg.funding_extreme_floor) / cfg.funding_extreme_span)
    oi_rise = oi[oi_ts] / oi_then - 1
    climbing = _clip(oi_rise / cfg.oi_rise_full)
    score = int((100 * extreme * climbing).quantize(ONE, rounding=ROUND_HALF_UP))
    mid = median(values)
    crowded = "long" if current > mid else "short" if current < mid else None
    sign = "+" if oi_rise >= 0 else ""
    explain = (
        f"chop {score}/100: funding at the {_percent(funding_pct)}th percentile of "
        f"{cfg.window_days}d (crowded side: {crowded or 'none'}), "
        f"oi {sign}{_percent(oi_rise)}% over {cfg.oi_lookback_h}h"
    )
    return ChopResult(
        status="ok",
        score=score,
        funding_pct=funding_pct,
        extreme=extreme,
        oi_rise=oi_rise,
        climbing=climbing,
        crowded_side=crowded,
        funding_coverage=funding_cov,
        oi_coverage=oi_cov,
        explain=explain,
    )
