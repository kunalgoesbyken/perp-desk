import pytest
from gate_support import D, ctx, order

from desk.risk.gate import check
from desk.risk.models import OpenOrder, Position


def _failed(result) -> list[str]:
    return [c.name for c in result.checks if not c.passed]


def test_resting_opening_orders_count_toward_the_worst_case_position() -> None:
    resting = (OpenOrder(symbol="BTC", side="buy", size=D("0.0166"), reduce_only=False),)
    assert _failed(check(order(), ctx(open_orders=resting))) == ["max_position_per_symbol"]


def test_resting_reduce_only_orders_do_not_count() -> None:
    resting = (OpenOrder(symbol="BTC", side="buy", size=D("0.5"), reduce_only=True),)
    assert check(order(), ctx(open_orders=resting)).passed


def test_a_resting_sell_does_not_hide_a_resting_buy() -> None:
    resting = (
        OpenOrder(symbol="BTC", side="buy", size=D("0.0166"), reduce_only=False),
        OpenOrder(symbol="BTC", side="sell", size=D("0.0166"), reduce_only=False),
    )
    assert "max_position_per_symbol" in _failed(check(order(), ctx(open_orders=resting)))


def test_total_exposure_adds_other_symbols_positions_at_their_own_marks() -> None:
    positions = (Position(symbol="ETH", base=D("0.6")),)
    assert check(order(), ctx(positions=positions)).passed
    over = ctx(
        positions=(Position(symbol="ETH", base=D("0.6")),), limit_changes={"max_total_exposure_usd": 1900}
    )
    assert _failed(check(order(), over)) == ["max_total_exposure"]


def test_short_positions_count_by_absolute_size() -> None:
    positions = (Position(symbol="ETH", base=D("-0.6")),)
    over = ctx(positions=positions, limit_changes={"max_total_exposure_usd": 1900})
    assert _failed(check(order(), over)) == ["max_total_exposure"]


def test_a_missing_mark_for_the_ordered_symbol_fails_closed_without_raising() -> None:
    result = check(order(), ctx(marks={}))
    assert set(_failed(result)) == {
        "max_position_per_symbol",
        "max_total_exposure",
        "max_leverage",
        "price_band",
        "rebase_sanity",
        "stale_data",
        "stop_side",
    }


def test_a_missing_mark_for_another_symbols_position_fails_total_exposure_only() -> None:
    positions = (Position(symbol="ETH", base=D("0.1")),)
    result = check(order(), ctx(positions=positions, marks={"BTC": D("60000")}))
    assert _failed(result) == ["max_total_exposure", "max_leverage"]


@pytest.mark.parametrize("equity", ["0", "-5"])
def test_non_positive_equity_fails_leverage_closed(equity) -> None:
    assert _failed(check(order(), ctx(equity=D(equity)))) == ["max_leverage"]


def test_effective_leverage_is_post_trade_exposure_over_equity() -> None:
    result = check(order(leverage=D("1")), ctx(equity=D("39"), limit_changes={"max_leverage": 3}))
    leverage = next(c for c in result.checks if c.name == "max_leverage")
    assert not leverage.passed
    assert D(leverage.observed) == D("120") / D("39")


def test_daily_loss_blocks_at_the_limit_and_not_one_cent_before() -> None:
    assert check(order(), ctx(daily_pnl=D("-149.99"))).passed
    assert _failed(check(order(), ctx(daily_pnl=D("-150")))) == ["max_daily_loss"]
    assert check(order(), ctx(daily_pnl=D("25"))).passed


def test_a_symbol_with_no_market_meta_fails_venue_rules() -> None:
    assert _failed(check(order(), ctx(markets={}))) == ["venue_rules"]


def test_an_order_for_another_network_than_the_context_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="network"):
        check(order(network="mainnet"), ctx())


def test_a_market_meta_for_another_symbol_is_a_programming_error() -> None:
    from support import ETH

    with pytest.raises(ValueError, match="meta"):
        check(order(), ctx(markets={"BTC": ETH}))
