from decimal import Decimal

import pytest
from support import BTC, ETH, SOL

from desk.exec.units import UnitsError, scale_order, scale_price, scale_size

D = Decimal


@pytest.mark.parametrize(
    ("meta", "size", "expected"),
    [
        (BTC, "0.002345678", 234),
        (BTC, "0.00234", 234),
        (BTC, "1", 100000),
        (ETH, "0.0059", 59),
        (SOL, "0.0509", 50),
        (BTC, "0.000001", 0),
    ],
)
def test_size_is_floored_to_the_lot(meta, size, expected) -> None:
    assert scale_size(meta, D(size)) == expected


@pytest.mark.parametrize(
    ("side", "role", "px", "expected"),
    [
        ("buy", "limit", "60000.07", 600000),
        ("sell", "limit", "60000.07", 600001),
        ("buy", "limit", "60000.1", 600001),
        ("sell", "limit", "60000.1", 600001),
        ("sell", "stop_loss", "59000.04", 590000),
        ("buy", "stop_loss", "59000.04", 590001),
        ("sell", "take_profit", "61000.04", 610001),
        ("buy", "take_profit", "61000.04", 610000),
    ],
)
def test_price_rounds_away_from_crossing_and_stops_never_trigger_early(side, role, px, expected) -> None:
    assert scale_price(BTC, D(px), side, role) == expected


@pytest.mark.parametrize("px", ["0.00001", "0.09"])
def test_price_below_one_tick_is_rejected_when_it_rounds_to_zero(px) -> None:
    with pytest.raises(UnitsError) as err:
        scale_price(BTC, D(px), "buy", "limit")
    assert err.value.code == "price_zero"


def test_forty_digit_price_is_scaled_without_losing_precision() -> None:
    px = D("12345.1234567890123456789012345678")
    assert scale_price(ETH, px, "buy", "limit") == 1234512
    assert scale_price(ETH, px, "sell", "limit") == 1234513


def test_order_carries_integers_and_the_exact_notional() -> None:
    scaled = scale_order(BTC, size=D("0.002345678"), side="buy", price=D("60000.07"), order_type="limit")
    assert (scaled.base_amount, scaled.price, scaled.trigger_price) == (234, 600000, None)
    assert scaled.notional == D("0.00234") * D("60000.0")


def test_stop_order_scales_the_trigger_with_its_own_rounding() -> None:
    scaled = scale_order(
        BTC,
        size=D("0.01"),
        side="sell",
        price=D("58000.09"),
        order_type="stop_loss",
        trigger_price=D("59000.04"),
    )
    assert (scaled.price, scaled.trigger_price) == (580001, 590000)
