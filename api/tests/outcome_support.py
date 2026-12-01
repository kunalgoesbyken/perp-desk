from datetime import UTC, datetime, timedelta
from decimal import Decimal

from desk import config
from desk.agents.intent import OrderIntent
from desk.scoring.outcomes import Candle

D = Decimal
T0 = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
STEP = timedelta(minutes=15)
CFG = config.scoring()


def close(a, b) -> bool:
    return abs(a - b) < D("1e-18")


def cfg(maker: str = "0", taker: str = "0", threshold: str = "10", horizon_h: int = 4):
    return CFG.model_copy(
        update={
            "fee_bps": CFG.fee_bps.model_copy(update={"maker": D(maker), "taker": D(taker)}),
            "no_trade_threshold_bps": D(threshold),
            "horizon_h": horizon_h,
        }
    )


def candles(overrides: dict[int, dict] | None = None, n: int = 16, price: str = "100", start=T0):
    overrides = overrides or {}
    out = []
    for i in range(n):
        p = D(price)
        row = {
            "open": p,
            "high": p,
            "low": p,
            "close": p,
            **{k: D(v) for k, v in overrides.get(i, {}).items()},
        }
        out.append(Candle(open_time=start + STEP * i, close_time=start + STEP * (i + 1), **row))
    return out


def funding(rate: str = "0", hours=(13, 14, 15, 16)):
    return [(T0.replace(hour=h), D(rate)) for h in hours]


def intent(side: str = "buy", **changes) -> OrderIntent:
    base = {
        "symbol": "BTC",
        "side": side,
        "notional_usd": "100",
        "order_type": "market",
        "limit_price": "100",
        "leverage": "2",
        "stop_loss": "50" if side == "buy" else "200",
        "take_profit": "200" if side == "buy" else "50",
        "reduce_only": False,
        "tif": "ioc",
        "thesis": "t",
        "invalidation": "i",
    }
    return OrderIntent(**{**base, **changes})
