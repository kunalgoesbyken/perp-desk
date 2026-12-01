import pytest
from anchor_support import ATR, CFG, ROWS, D, anchors

from desk.agents.anchors import AnchorError, BookTopRow, CandleRow, MarketCtxRow, resolve


def _codes(**kwargs) -> list[str]:
    side = kwargs.pop("side", "buy")
    atr = kwargs.pop("atr", ATR)
    with pytest.raises(AnchorError) as err:
        resolve(anchors(**kwargs), side, ROWS, atr, CFG)
    return [v.code for v in err.value.violations]


def test_every_unknown_ref_is_reported_and_none_is_ignored() -> None:
    err_codes = _codes(entry_ref="nope:1", stop_ref="nope:2", tp_ref="nope:3")
    assert err_codes == ["unknown_ref"] * 3


def test_an_unknown_tp_ref_is_an_error_even_when_the_tp_is_an_r_multiple() -> None:
    assert _codes(tp_ref="nope:3", tp_mode="r_multiple") == ["unknown_ref"]


@pytest.mark.parametrize(("mult", "ok"), [(0.5, True), (4, True), (0.49, False), (4.01, False)])
def test_stop_must_be_between_half_and_four_atr_from_the_entry(mult, ok) -> None:
    kwargs = {"entry_offset_bps": 0, "stop_value": mult}
    if ok:
        assert resolve(anchors(**kwargs), "buy", ROWS, ATR, CFG).stop_loss == D(60000) - D(str(mult)) * ATR
    else:
        assert _codes(**kwargs) == ["stop_distance"]


def test_limits_come_from_config_not_from_the_code() -> None:
    tight = CFG.model_copy(update={"stop_atr_max": D("1")})
    with pytest.raises(AnchorError):
        resolve(anchors(entry_offset_bps=0, stop_value=1.5), "buy", ROWS, ATR, tight)


def test_a_long_stop_above_the_entry_is_the_wrong_side() -> None:
    assert _codes(entry_offset_bps=0, stop_ref="market_ctx:BTC:high", stop_value=1) == ["stop_side"]


def test_a_short_stop_below_the_entry_is_the_wrong_side() -> None:
    assert _codes(side="sell", entry_offset_bps=0, stop_ref="candle:BTC:15m:low", stop_value=1) == [
        "stop_side"
    ]


def test_take_profit_at_or_behind_the_entry_is_rejected() -> None:
    codes = _codes(entry_offset_bps=0, tp_ref="candle:BTC:15m:low", tp_mode="offset_bps", tp_value=10)
    assert codes == ["tp_side"]


@pytest.mark.parametrize("atr", ["0", "-5", "NaN", "Infinity"])
def test_a_non_positive_atr_is_rejected(atr) -> None:
    assert _codes(atr=D(atr)) == ["bad_atr"]


def test_an_entry_offset_that_drives_the_price_to_zero_is_rejected() -> None:
    assert "non_positive_price" in _codes(entry_offset_bps=-10000)


def test_a_stop_that_falls_below_zero_is_rejected() -> None:
    assert "non_positive_price" in _codes(
        entry_ref="market_ctx:BTC:t1",
        entry_offset_bps=0,
        stop_ref="candle:BTC:15m:low",
        stop_value=200,
        atr=D("400"),
    )


def test_several_violations_are_reported_together_for_the_repair_loop() -> None:
    codes = _codes(
        side="sell",
        entry_offset_bps=0,
        stop_ref="candle:BTC:15m:low",
        stop_value=0.1,
        atr=D(100),
    )
    assert codes == ["stop_side", "stop_distance"]


def test_malformed_rows_cannot_be_built() -> None:
    with pytest.raises(ValueError, match="crossed"):
        BookTopRow(best_bid=D("60010"), best_ask=D("59990"))
    with pytest.raises(ValueError, match="positive"):
        BookTopRow(best_bid=D("0"), best_ask=D("59990"))
    with pytest.raises(ValueError, match="positive"):
        MarketCtxRow(mark=D("-1"))
    with pytest.raises(ValueError, match="range"):
        CandleRow(open=D("1"), high=D("1"), low=D("2"), close=D("1"))
    with pytest.raises(ValueError, match="positive"):
        MarketCtxRow(mark=D("NaN"))
