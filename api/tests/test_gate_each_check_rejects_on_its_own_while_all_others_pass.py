import pytest
from gate_support import CHECK_NAMES, D, ctx, order, reduce_order

from desk.risk.gate import check
from desk.risk.models import Position

CASES = [
    ("kill_switch", {}, {"killed": True}),
    ("network_unlocked", {}, {"locked": True}),
    ("symbol_allowlist", {}, {"limit_changes": {"symbol_allowlist": ("ETH", "SOL")}}),
    ("max_order_notional", {}, {"limit_changes": {"max_order_notional_usd": 100}}),
    ("max_position_per_symbol", {}, {"limit_changes": {"max_position_usd_per_symbol": 100}}),
    ("max_total_exposure", {}, {"limit_changes": {"max_total_exposure_usd": 100}}),
    ("max_leverage", {"leverage": D("5")}, {}),
    ("max_leverage", {}, {"limit_changes": {"max_leverage": 0.1}}),
    ("max_daily_loss", {}, {"daily_pnl": D("-150")}),
    ("price_band", {"price": D("61000")}, {}),
    ("rebase_sanity", {}, {"ref_marks": {"BTC": D("59000")}}),
    ("rebase_sanity", {}, {"ref_mark_age_s": D("31")}),
    ("stale_data", {}, {"mark_age_s": D("16")}),
    ("stop_required", {"stop_loss": None}, {}),
    ("stop_side", {"stop_loss": D("61000")}, {}),
    ("venue_rules", {"size": D("0.00001")}, {}),
    ("venue_rules", {}, {"limit_changes": {"min_notional_usd": 200}}),
    ("mode", {}, {"force_approval": True, "mode": "auto"}),
]


def test_the_baseline_order_passes_every_check_in_plan_order() -> None:
    result = check(order(), ctx())
    assert result.passed
    assert tuple(c.name for c in result.checks) == CHECK_NAMES
    assert not any(c.skipped for c in result.checks)


@pytest.mark.parametrize(("name", "order_changes", "ctx_changes"), CASES)
def test_one_broken_input_fails_exactly_its_own_check(name, order_changes, ctx_changes) -> None:
    result = check(order(**order_changes), ctx(**ctx_changes))
    assert not result.passed
    assert [c.name for c in result.checks if not c.passed] == [name]
    assert len(result.checks) == len(CHECK_NAMES)


def test_reduce_only_validity_fails_alone_for_a_reduce_with_no_position() -> None:
    result = check(reduce_order(), ctx())
    assert [c.name for c in result.checks if not c.passed] == ["reduce_only_valid"]


def test_every_check_records_what_it_saw_and_why() -> None:
    result = check(order(), ctx(limit_changes={"max_order_notional_usd": 100}))
    notional = next(c for c in result.checks if c.name == "max_order_notional")
    assert (D(notional.observed), D(notional.limit)) == (D(120), D(100))
    assert "120" in notional.message
    assert all(c.message for c in result.checks)


def test_a_gate_result_serialises_for_the_audit_row() -> None:
    payload = check(order(), ctx()).checks_json()
    assert [row["name"] for row in payload] == list(CHECK_NAMES)
    assert set(payload[0]) == {"name", "passed", "observed", "limit", "message", "skipped"}


def test_the_positions_of_other_symbols_do_not_fail_the_ordered_symbols_check() -> None:
    result = check(order(), ctx(positions=(Position(symbol="ETH", base=D("0.1")),)))
    assert result.passed
