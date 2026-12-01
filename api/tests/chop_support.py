from datetime import UTC, datetime, timedelta
from decimal import Decimal

from desk import config

D = Decimal
AS_OF = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
DAYS = 5
HOURS = DAYS * 24
CFG = config.chop().model_copy(update={"window_days": DAYS})


def hourly(values: list[Decimal], as_of: datetime = AS_OF) -> list[tuple[datetime, Decimal]]:
    n = len(values)
    return [(as_of - timedelta(hours=n - 1 - i), v) for i, v in enumerate(values)]


def funding_at(pct_less: int, ties: int, above: int) -> list[Decimal]:
    below = [D("0.0001") * (i + 1) - D("0.05") for i in range(pct_less)]
    cur = D("0.01")
    higher = [D("0.02") + D("0.0001") * i for i in range(above)]
    return [*below, *([cur] * (ties - 1)), *higher, cur]


def flat_oi(rise: Decimal = Decimal(0)) -> list[Decimal]:
    series = [D(100)] * HOURS
    series[-1] = D(100) * (1 + rise)
    return series
