from dataclasses import dataclass
from decimal import Context, Decimal

_EXACT = Context(prec=60)


@dataclass(frozen=True)
class Rebased:
    ref_level: Decimal
    target_level: Decimal
    ratio: Decimal


def _positive(value: Decimal, name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be a positive finite number, got {value}")


def rebase(ref_level: Decimal, *, ref_mark: Decimal, target_mark: Decimal) -> Rebased:
    _positive(ref_level, "ref_level")
    _positive(ref_mark, "ref_mark")
    _positive(target_mark, "target_mark")
    target = _EXACT.divide(_EXACT.multiply(ref_level, target_mark), ref_mark)
    return Rebased(ref_level=ref_level, target_level=target, ratio=_EXACT.divide(target_mark, ref_mark))
