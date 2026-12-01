from outcome_support import T0, D, candles, cfg, close, funding, intent

from desk.scoring.outcomes import score_intent


def _score(i, c, spread="0", config=None):
    return score_intent(i, T0, c, funding(), D(spread), config or cfg())


LONG = intent("buy", stop_loss="95", take_profit="110")
SHORT = intent("sell", stop_loss="105", take_profit="90")


def test_a_candle_touching_both_levels_is_a_stop_loss() -> None:
    out = _score(LONG, candles({5: {"low": "95", "high": "110"}, 15: {"close": "130"}}))
    assert out.details["exit_reason"] == "stop_loss"
    assert out.net_bps == D(-500)
    assert out.hit is False


def test_a_short_touching_both_levels_is_also_a_stop_loss() -> None:
    out = _score(SHORT, candles({5: {"low": "90", "high": "105"}}))
    assert (out.details["exit_reason"], out.net_bps) == ("stop_loss", D(-500))


def test_only_the_target_touched_exits_at_the_target() -> None:
    out = _score(LONG, candles({5: {"high": "110"}, 15: {"close": "50"}}))
    assert (out.details["exit_reason"], out.net_bps, out.hit) == ("take_profit", D(1000), True)


def test_the_first_level_reached_in_time_wins() -> None:
    out = _score(LONG, candles({3: {"high": "110"}, 7: {"low": "95"}}))
    assert out.details["exit_reason"] == "take_profit"
    out = _score(LONG, candles({3: {"low": "95"}, 7: {"high": "110"}}))
    assert out.details["exit_reason"] == "stop_loss"


def test_a_level_touched_exactly_counts() -> None:
    assert _score(LONG, candles({2: {"low": "95"}})).details["exit_reason"] == "stop_loss"
    assert _score(LONG, candles({2: {"low": "95.01"}})).details["exit_reason"] == "horizon"


def test_a_stop_exit_crosses_the_spread_but_a_target_fill_does_not() -> None:
    stop = _score(LONG, candles({5: {"low": "95"}}), spread="10")
    target = _score(LONG, candles({5: {"high": "110"}}), spread="10")
    entry = D(100) * (1 + D("0.0005"))
    assert close(stop.net_bps, (D(95) * (1 - D("0.0005")) - entry) / entry * 10_000)
    assert close(target.net_bps, (D(110) - entry) / entry * 10_000)


def test_a_stop_pays_the_taker_fee_and_a_target_the_maker_fee() -> None:
    config = cfg(maker="1", taker="2")
    stop = _score(LONG, candles({5: {"low": "95"}}), config=config)
    target = _score(LONG, candles({5: {"high": "110"}}), config=config)
    assert stop.net_bps == D(-500) - D(4)
    assert target.net_bps == D(1000) - D(2) - D(1)


def test_levels_outside_the_candle_range_leave_the_trade_open_to_the_horizon() -> None:
    out = _score(LONG, candles({15: {"close": "104"}}))
    assert (out.details["exit_reason"], out.net_bps) == ("horizon", D(400))
