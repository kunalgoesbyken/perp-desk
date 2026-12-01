from datetime import UTC, datetime
from decimal import Decimal


def utcnow() -> datetime:
    return datetime.now(UTC)


def dec(value: float | Decimal) -> Decimal:
    return Decimal(str(value))


def to_ms(seconds: float) -> int:
    return round(seconds * 1000)
