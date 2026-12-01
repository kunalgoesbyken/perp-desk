from gate_support import D, ctx, reduce_order

from desk.risk.gate import check
from desk.risk.models import Position

HELD = (Position(symbol="BTC", base=D("0.002")),)


def _stop(**changes):
    base = {"order_type": "stop_loss", "tif": "ioc", "trigger_price": D("59500"), "price": D("59400")}
    return reduce_order(**{**base, **changes})


def _failed(result) -> list[str]:
    return [c.name for c in result.checks if not c.passed]


def test_a_trigger_order_whose_limit_is_near_both_trigger_and_mark_passes() -> None:
    assert check(_stop(), ctx(positions=HELD)).passed


def test_a_limit_far_from_its_trigger_is_rejected_even_when_the_trigger_is_near_the_mark() -> None:
    assert _failed(check(_stop(price=D("57700")), ctx(positions=HELD))) == ["price_band"]


def test_a_trigger_far_from_the_mark_is_rejected_even_when_the_limit_hugs_it() -> None:
    tight = ctx(positions=HELD, limit_changes={"trigger_band_bps": 50})
    assert _failed(check(_stop(), tight)) == ["price_band"]


def test_a_missing_mark_fails_the_band_for_trigger_orders_closed() -> None:
    assert "price_band" in _failed(check(_stop(), ctx(positions=HELD, marks={})))


def test_notional_uses_the_mark_when_it_is_above_the_limit_price() -> None:
    limit = {"max_order_notional_usd": 119}
    assert _failed(check(_stop(), ctx(positions=HELD, limit_changes=limit))) == ["max_order_notional"]


def test_notional_uses_the_trigger_when_it_is_above_both_limit_and_mark() -> None:
    take_profit = reduce_order(
        order_type="take_profit", tif="ioc", trigger_price=D("60500"), price=D("60400")
    )
    limit = {"max_order_notional_usd": 120.9}
    assert _failed(check(take_profit, ctx(positions=HELD, limit_changes=limit))) == ["max_order_notional"]
    assert check(take_profit, ctx(positions=HELD, limit_changes={"max_order_notional_usd": 121})).passed


def test_a_plain_limit_order_is_still_sized_at_the_larger_of_price_and_mark() -> None:
    from gate_support import order

    cheap_buy = order(price=D("59500"))
    assert check(cheap_buy, ctx(limit_changes={"max_order_notional_usd": 119.5})).failed == (
        "max_order_notional",
    )
