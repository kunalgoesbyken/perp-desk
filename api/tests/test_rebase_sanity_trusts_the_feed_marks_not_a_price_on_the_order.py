import pytest
from gate_support import D, ctx, order
from pydantic import ValidationError

from desk.risk.gate import check
from desk.risk.models import GateContext


def _failed(result) -> list[str]:
    return [c.name for c in result.checks if not c.passed]


def test_an_order_cannot_carry_its_own_reference_price() -> None:
    with pytest.raises(ValidationError):
        order(ref_px=D("60000"))


def test_the_reference_marks_are_a_context_field_filled_from_the_feed() -> None:
    assert "ref_marks" in GateContext.model_fields
    assert "ref_mark_age_s" in GateContext.model_fields


def test_target_and_reference_marks_that_agree_pass() -> None:
    assert check(order(), ctx()).passed


def test_a_target_mark_that_drifted_beyond_the_limit_from_the_reference_is_rejected() -> None:
    drifted = ctx(ref_marks={"BTC": D("59000")})
    assert _failed(check(order(), drifted)) == ["rebase_sanity"]


def test_drift_exactly_at_the_limit_passes_and_just_over_fails() -> None:
    at_limit = ctx(ref_marks={"BTC": D("50000")}, limit_changes={"rebase_max_bps": 2000})
    assert check(order(), at_limit).passed
    over = ctx(ref_marks={"BTC": D("50000")}, limit_changes={"rebase_max_bps": 1999.99})
    assert _failed(check(order(), over)) == ["rebase_sanity"]


def test_a_missing_reference_mark_fails_closed() -> None:
    assert _failed(check(order(), ctx(ref_marks={}))) == ["rebase_sanity"]


def test_an_unknown_reference_age_fails_closed() -> None:
    assert _failed(check(order(), ctx(ref_mark_age_s=None))) == ["rebase_sanity"]


def test_a_stale_reference_mark_is_rejected() -> None:
    assert _failed(check(order(), ctx(ref_mark_age_s=D("31")))) == ["rebase_sanity"]


def test_moving_the_order_price_cannot_hide_a_drifted_reference() -> None:
    drifted = ctx(ref_marks={"BTC": D("59000")})
    for price in ("60000", "59000", "60010"):
        assert "rebase_sanity" in _failed(check(order(price=D(price)), drifted))


def test_reduce_only_orders_do_not_need_a_reference_mark() -> None:
    from gate_support import reduce_order

    from desk.risk.models import Position

    held = (Position(symbol="BTC", base=D("0.002")),)
    result = check(reduce_order(size=D("0.001")), ctx(positions=held, ref_marks={}))
    assert result.passed
