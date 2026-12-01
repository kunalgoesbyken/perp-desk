import pytest
from gate_support import D, ctx, order, protective_order, reduce_order

from desk.risk.gate import check
from desk.risk.models import Position

LONG = (Position(symbol="BTC", base=D("0.002")),)


def _failed(result) -> list[str]:
    return [c.name for c in result.checks if not c.passed]


def _skipped(result) -> set[str]:
    return {c.name for c in result.checks if c.skipped}


def test_reduce_only_skips_stop_required_rebase_and_daily_loss_only() -> None:
    result = check(reduce_order(size=D("0.001")), ctx(positions=LONG))
    assert result.passed
    assert _skipped(result) == {"stop_required", "rebase_sanity", "max_daily_loss"}


def test_reduce_only_is_still_blocked_by_the_kill_switch() -> None:
    result = check(reduce_order(size=D("0.001")), ctx(positions=LONG, killed=True))
    assert _failed(result) == ["kill_switch"]


def test_reduce_only_is_still_blocked_on_a_locked_network() -> None:
    assert _failed(check(reduce_order(size=D("0.001")), ctx(positions=LONG, locked=True))) == [
        "network_unlocked"
    ]


def test_reduce_only_still_needs_a_fresh_mark_and_a_price_near_it() -> None:
    result = check(reduce_order(size=D("0.001"), price=D("62000")), ctx(positions=LONG, mark_age_s=D("99")))
    assert _failed(result) == ["price_band", "stale_data"]


def test_a_loss_limit_never_stops_a_reduce_only_order() -> None:
    result = check(reduce_order(size=D("0.001")), ctx(positions=LONG, daily_pnl=D("-9999")))
    assert result.passed


def test_reduce_only_must_oppose_the_position_and_fit_inside_it() -> None:
    same_side = reduce_order(side="buy", size=D("0.001"))
    too_big = reduce_order(size=D("0.003"))
    assert _failed(check(same_side, ctx(positions=LONG))) == ["reduce_only_valid"]
    assert _failed(check(too_big, ctx(positions=LONG))) == ["reduce_only_valid"]
    assert _failed(check(reduce_order(size=D("0.001")), ctx())) == ["reduce_only_valid"]


def test_a_short_position_is_reduced_by_a_buy() -> None:
    short = (Position(symbol="BTC", base=D("-0.002")),)
    assert check(reduce_order(side="buy", size=D("0.002")), ctx(positions=short)).passed


def test_protective_skips_only_the_checks_that_could_block_protection() -> None:
    hostile = ctx(
        positions=LONG,
        killed=True,
        locked=True,
        mark_age_s=D("999"),
        daily_pnl=D("-9999"),
        limit_changes={"symbol_allowlist": ("ETH",), "max_order_notional_usd": 1},
    )
    result = check(protective_order(size=D("0.002")), hostile)
    assert result.passed
    assert {c.name for c in result.checks if not c.skipped} == {
        "reduce_only_valid",
        "venue_rules",
        "stop_side",
        "price_band",
    }
    assert not result.requires_approval


@pytest.mark.parametrize(
    "changes",
    [
        {"size": D("0.003")},
        {"side": "buy"},
    ],
)
def test_a_protective_order_that_could_open_or_grow_a_position_is_rejected(changes) -> None:
    result = check(protective_order(**changes), ctx(positions=LONG, killed=True))
    assert "reduce_only_valid" in _failed(result)


def test_a_protective_order_with_no_position_is_rejected() -> None:
    assert _failed(check(protective_order(), ctx())) == ["reduce_only_valid"]


def test_a_protective_order_still_has_to_satisfy_venue_rules() -> None:
    result = check(protective_order(size=D("0.00001")), ctx(positions=(Position(symbol="BTC", base=D("1")),)))
    assert _failed(result) == ["venue_rules"]


def test_opening_orders_are_all_evaluated_with_nothing_skipped() -> None:
    assert _skipped(check(order(), ctx())) == set()


def test_opening_and_reduce_orders_need_approval_while_the_mode_is_approval() -> None:
    assert check(order(), ctx()).requires_approval
    assert check(reduce_order(size=D("0.001")), ctx(positions=LONG)).requires_approval
    assert not check(order(), ctx(mode="auto")).requires_approval
