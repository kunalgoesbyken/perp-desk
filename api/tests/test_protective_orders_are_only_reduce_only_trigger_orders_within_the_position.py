import pytest
from gate_support import NOW, D, ctx, order, protective_order
from pydantic import ValidationError

from desk.risk.gate import GateRejected, ProtectiveOrder, check
from desk.risk.models import Position

HELD = (Position(symbol="BTC", base=D("0.002")),)


def _failed(result) -> list[str]:
    return [c.name for c in result.checks if not c.passed]


@pytest.mark.parametrize(("order_type", "tif"), [("limit", "ioc"), ("market", "gtt")])
def test_a_protective_limit_or_resting_market_order_cannot_even_be_described(order_type, tif) -> None:
    with pytest.raises(ValidationError, match="immediate-or-cancel"):
        order(
            order_class="protective",
            order_type=order_type,
            reduce_only=True,
            side="sell",
            tif=tif,
            stop_loss=None,
        )


@pytest.mark.parametrize("order_type", ["stop_loss", "take_profit"])
def test_a_reduce_only_trigger_order_within_the_position_is_protective(order_type) -> None:
    trigger = D("59500") if order_type == "stop_loss" else D("60500")
    request = protective_order(order_type=order_type, trigger_price=trigger, price=trigger - D("100"))
    context = ctx(positions=HELD)
    assert check(request, context).passed
    built = ProtectiveOrder.build(check(request, context), request, context, 1, "watchdog", NOW)
    assert built.order == request


def test_a_protective_stop_on_the_wrong_side_of_the_mark_is_rejected() -> None:
    request = protective_order(trigger_price=D("60500"), price=D("60400"))
    assert _failed(check(request, ctx(positions=HELD, killed=True))) == ["stop_side"]


def test_a_protective_order_priced_far_from_the_mark_is_rejected() -> None:
    request = protective_order(trigger_price=D("59900"), price=D("55000"))
    assert "price_band" in _failed(check(request, ctx(positions=HELD, killed=True)))


def test_build_refuses_a_protective_order_that_fails_stop_side_or_band() -> None:
    context = ctx(positions=HELD)
    for request in (
        protective_order(trigger_price=D("60500"), price=D("60400")),
        protective_order(trigger_price=D("59900"), price=D("55000")),
    ):
        with pytest.raises(GateRejected):
            ProtectiveOrder.build(check(request, context), request, context, 1, "watchdog", NOW)


def test_protective_orders_still_ignore_the_kill_switch_lock_and_size_caps() -> None:
    hostile = ctx(
        positions=HELD,
        killed=True,
        locked=True,
        mark_age_s=D("999"),
        daily_pnl=D("-9999"),
        limit_changes={"symbol_allowlist": ("ETH",), "max_order_notional_usd": 1},
    )
    assert check(protective_order(), hostile).passed
