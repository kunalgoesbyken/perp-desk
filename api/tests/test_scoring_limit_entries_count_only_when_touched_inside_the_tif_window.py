from outcome_support import T0, D, candles, cfg, close, funding, intent

from desk.scoring.outcomes import score_intent


def _limit(side="buy", tif="gtt", limit="99", **changes):
    stop, tp = ("90", "120") if side == "buy" else ("120", "90")
    return intent(
        side,
        order_type="limit",
        tif=tif,
        limit_price=limit,
        stop_loss=changes.pop("stop_loss", stop),
        take_profit=changes.pop("take_profit", tp),
    )


def _score(i, c, config=None):
    return score_intent(i, T0, c, funding(), D(0), config or cfg())


def test_a_limit_never_touched_in_the_window_is_not_filled() -> None:
    out = _score(_limit(), candles({15: {"close": "102"}}))
    assert (out.status, out.filled, out.net_bps, out.hit) == ("not_filled", False, None, None)


def test_a_buy_limit_touched_on_the_last_candle_of_the_window_fills_at_the_limit() -> None:
    out = _score(_limit(), candles({15: {"low": "99", "close": "102"}}))
    assert (out.status, out.filled) == ("scored", True)
    assert out.details["entry_px"] == "99"


def test_a_buy_limit_one_tick_above_the_candle_low_range_is_not_touched() -> None:
    assert _score(_limit(limit="98.99"), candles({15: {"low": "99"}})).status == "not_filled"


def test_a_sell_limit_needs_the_high_to_reach_it() -> None:
    assert _score(_limit("sell", limit="101"), candles({4: {"high": "100.99"}})).status == "not_filled"
    assert _score(_limit("sell", limit="101"), candles({4: {"high": "101"}})).filled


def test_an_ioc_limit_only_gets_the_first_candle() -> None:
    late = candles({1: {"low": "99"}})
    assert _score(_limit(tif="ioc"), late).status == "not_filled"
    first = candles({0: {"low": "99"}})
    assert _score(_limit(tif="ioc"), first).filled


def test_a_post_only_limit_rests_like_gtt() -> None:
    assert _score(_limit(tif="post_only"), candles({9: {"low": "99"}})).filled


def test_a_limit_fill_pays_the_maker_fee_and_no_entry_spread() -> None:
    out = score_intent(
        _limit(),
        T0,
        candles({0: {"low": "99"}, 15: {"close": "102"}}),
        funding(),
        D(10),
        cfg(maker="1", taker="3"),
    )
    exit_ = D(102) * (1 - D("0.0005"))
    assert close(out.net_bps, (exit_ - D(99)) / D(99) * 10_000 - D(1) - D(3))


def test_the_entry_candle_itself_can_stop_the_trade_out() -> None:
    out = _score(_limit(stop_loss="98"), candles({3: {"low": "97"}}))
    assert out.details["exit_reason"] == "stop_loss"
    assert D(out.details["entry_px"]) == D(99)


def test_a_fill_in_the_middle_starts_the_hold_from_that_candle() -> None:
    out = _score(_limit(), candles({6: {"low": "99"}, 15: {"close": "102"}}))
    assert out.details["entry_ts"] == T0.replace(hour=13, minute=30).isoformat()
