from gate_support import D, ctx, order, reduce_order

from desk.risk.gate import check
from desk.risk.models import Position

OVER = (Position(symbol="BTC", base=D("0.05")),)
TIGHT = {"equity": D("500")}


def _failed(result) -> list[str]:
    return [c.name for c in result.checks if not c.passed]


def test_an_opening_order_on_an_oversized_position_breaches_all_three_post_trade_limits() -> None:
    assert _failed(check(order(), ctx(positions=OVER, **TIGHT))) == [
        "max_position_per_symbol",
        "max_total_exposure",
        "max_leverage",
    ]


def test_a_reduce_only_order_on_the_same_position_passes_because_it_lowers_every_figure() -> None:
    assert check(reduce_order(size=D("0.002")), ctx(positions=OVER, **TIGHT)).passed


def test_a_sell_that_shrinks_the_position_without_the_reduce_flag_is_also_allowed() -> None:
    result = check(order(side="sell", stop_loss=D("61000")), ctx(positions=OVER, **TIGHT))
    assert result.passed


def test_flipping_through_zero_into_a_bigger_position_is_still_rejected() -> None:
    flip = order(side="sell", size=D("0.2"), stop_loss=D("61000"))
    assert "max_position_per_symbol" in _failed(check(flip, ctx(positions=OVER, **TIGHT)))
