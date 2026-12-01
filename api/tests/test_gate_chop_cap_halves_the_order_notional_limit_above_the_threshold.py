import pytest
from gate_support import ctx, order

from desk.config import ChopCap
from desk.risk.gate import check


def _notional_passes(chop_score, cap_usd) -> bool:
    result = check(order(), ctx(chop_score=chop_score, limit_changes={"max_order_notional_usd": cap_usd}))
    return next(c for c in result.checks if c.name == "max_order_notional").passed


@pytest.mark.parametrize(
    ("chop_score", "cap_usd", "passes"),
    [
        (0, 120, True),
        (70, 120, True),
        (71, 240, True),
        (71, 239.98, False),
        (100, 240, True),
        (None, 240, True),
        (None, 239.98, False),
        (70, 119.99, False),
    ],
)
def test_cap_halves_above_the_threshold_and_an_unknown_score_counts_as_high(
    chop_score, cap_usd, passes
) -> None:
    assert _notional_passes(chop_score, cap_usd) is passes


def test_cap_multiplier_and_threshold_come_from_config() -> None:
    base = {"max_order_notional_usd": 120}
    same = ChopCap(threshold=10, multiplier=1)
    assert check(order(), ctx(chop_score=50, limit_changes={**base, "chop_size_cap": same})).passed
    quarter = ChopCap(threshold=10, multiplier=0.25)
    result = check(order(), ctx(chop_score=50, limit_changes={**base, "chop_size_cap": quarter}))
    assert [c.name for c in result.checks if not c.passed] == ["max_order_notional"]
