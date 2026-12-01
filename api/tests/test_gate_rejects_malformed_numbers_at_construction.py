import pytest
from gate_support import D, ctx, order
from pydantic import ValidationError

from desk.risk.gate import OpenOrder, Position


@pytest.mark.parametrize("field", ["size", "price", "leverage", "stop_loss", "ref_px"])
@pytest.mark.parametrize("bad", ["0", "-1", "NaN", "Infinity"])
def test_non_positive_or_non_finite_order_amounts_cannot_be_built(field, bad) -> None:
    with pytest.raises(ValidationError):
        order(**{field: D(bad)})


@pytest.mark.parametrize("field", ["equity", "daily_pnl"])
@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_context_figures_cannot_be_built(field, bad) -> None:
    with pytest.raises(ValidationError):
        ctx(**{field: D(bad)})


def test_a_nan_mark_cannot_be_built() -> None:
    with pytest.raises(ValidationError):
        ctx(marks={"BTC": D("NaN")})


def test_class_and_reduce_only_flag_must_agree() -> None:
    with pytest.raises(ValidationError, match="reduce"):
        order(order_class="opening", reduce_only=True)
    with pytest.raises(ValidationError, match="reduce"):
        order(order_class="reduce_only", reduce_only=False)
    with pytest.raises(ValidationError, match="reduce"):
        order(order_class="protective", reduce_only=False)


def test_trigger_orders_need_a_trigger_and_other_orders_must_not_have_one() -> None:
    with pytest.raises(ValidationError, match="trigger"):
        order(order_type="stop_loss", tif="ioc")
    with pytest.raises(ValidationError, match="trigger"):
        order(trigger_price=D("59000"))


def test_unknown_fields_and_unknown_networks_are_rejected() -> None:
    with pytest.raises(ValidationError):
        order(surprise=1)
    with pytest.raises(ValidationError):
        order(network="devnet")


def test_duplicate_positions_for_a_symbol_are_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        ctx(positions=(Position(symbol="BTC", base=D("1")), Position(symbol="BTC", base=D("2"))))


def test_resting_orders_need_a_positive_size() -> None:
    with pytest.raises(ValidationError):
        OpenOrder(symbol="BTC", side="buy", size=D("0"), reduce_only=False)
