from decimal import Decimal

import pytest
from support import BTC, SOL

from desk.exec.units import UnitsError, scale_order, scale_price, scale_size

D = Decimal


def _order(meta=BTC, size="0.01", price="60000", side="buy", order_type="limit", trigger=None):
    return scale_order(
        meta,
        size=D(size),
        side=side,
        price=D(price),
        order_type=order_type,
        trigger_price=None if trigger is None else D(trigger),
    )


def _code(**kwargs) -> str:
    with pytest.raises(UnitsError) as err:
        _order(**kwargs)
    return err.value.code


def test_size_below_min_base_is_rejected() -> None:
    assert _code(size="0.00019") == "below_min_base"


def test_size_exactly_at_min_base_is_accepted() -> None:
    assert _order(size="0.0002", price="60000").base_amount == 20


def test_notional_below_min_quote_is_rejected_even_when_base_passes() -> None:
    assert _code(meta=SOL, size="0.05", price="10") == "below_min_quote"


def test_notional_exactly_at_min_quote_is_accepted() -> None:
    assert _order(meta=SOL, size="1", price="10").notional == D("10")


def test_notional_is_measured_after_the_lot_floor() -> None:
    assert _code(size="0.000209", price="49000") == "below_min_quote"


def test_price_at_uint32_max_is_accepted_and_one_above_is_rejected() -> None:
    assert scale_price(BTC, D("429496729.5"), "buy", "limit") == 2**32 - 1
    with pytest.raises(UnitsError) as err:
        scale_price(BTC, D("429496729.6"), "buy", "limit")
    assert err.value.code == "price_overflow"


def test_base_at_uint48_max_is_accepted_and_one_above_is_rejected() -> None:
    assert scale_size(BTC, D("2814749767.10655")) == 2**48 - 1
    with pytest.raises(UnitsError) as err:
        scale_size(BTC, D("2814749767.10656"))
    assert err.value.code == "base_overflow"


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity", "-Infinity", "sNaN"])
def test_non_positive_or_non_finite_size_and_price_are_rejected(value) -> None:
    with pytest.raises(UnitsError) as err:
        scale_size(BTC, D(value))
    assert err.value.code == "non_positive"
    with pytest.raises(UnitsError) as err:
        scale_price(BTC, D(value), "buy", "limit")
    assert err.value.code == "non_positive"


def test_absurd_exponents_are_rejected_without_building_a_huge_integer() -> None:
    with pytest.raises(UnitsError):
        scale_size(BTC, D("1E+999999"))
    with pytest.raises(UnitsError):
        scale_price(BTC, D("1E+999999"), "sell", "limit")


def test_floats_are_refused_instead_of_silently_converted() -> None:
    with pytest.raises(TypeError):
        scale_size(BTC, 0.01)


def test_stop_without_trigger_and_limit_with_trigger_are_rejected() -> None:
    assert _code(order_type="stop_loss", side="sell") == "trigger_mismatch"
    assert _code(order_type="limit", trigger="59000") == "trigger_mismatch"
    assert _code(order_type="market", trigger="59000") == "trigger_mismatch"
