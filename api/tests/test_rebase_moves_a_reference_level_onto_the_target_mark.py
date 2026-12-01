from decimal import Decimal

import pytest

from desk.exec.rebase import rebase

D = Decimal


def test_level_is_scaled_by_the_mark_ratio_and_both_prices_are_returned() -> None:
    out = rebase(D("60000"), ref_mark=D("60000"), target_mark=D("60090"))
    assert out.ref_level == D("60000")
    assert out.target_level == D("60090")
    assert out.ratio == D("60090") / D("60000")


def test_equal_marks_leave_the_level_unchanged() -> None:
    assert rebase(D("123.456"), ref_mark=D("77"), target_mark=D("77")).target_level == D("123.456")


def test_a_target_mark_below_the_reference_moves_the_level_down() -> None:
    assert rebase(D("3000"), ref_mark=D("3000"), target_mark=D("2988.3")).target_level == D("2988.3")


@pytest.mark.parametrize("bad", ["0", "-1", "NaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("field", ["ref_level", "ref_mark", "target_mark"])
def test_non_positive_or_non_finite_inputs_are_rejected(field, bad) -> None:
    args = {"ref_level": D("100"), "ref_mark": D("100"), "target_mark": D("100")}
    args[field] = D(bad)
    with pytest.raises(ValueError, match=field):
        rebase(args["ref_level"], ref_mark=args["ref_mark"], target_mark=args["target_mark"])


def test_floats_are_refused() -> None:
    with pytest.raises(TypeError):
        rebase(100.0, ref_mark=D("100"), target_mark=D("100"))


def test_tiny_and_huge_marks_stay_exact() -> None:
    assert rebase(D("5E-8"), ref_mark=D("1E-8"), target_mark=D("2E-8")).target_level == D("1E-7")
    assert rebase(D("3E12"), ref_mark=D("1E12"), target_mark=D("4E12")).target_level == D("12E12")


def test_rebasing_there_and_back_returns_the_original_level() -> None:
    there = rebase(D("61234.5"), ref_mark=D("60000"), target_mark=D("60190.7"))
    back = rebase(there.target_level, ref_mark=D("60190.7"), target_mark=D("60000"))
    assert abs(back.target_level - D("61234.5")) < D("1E-30")
