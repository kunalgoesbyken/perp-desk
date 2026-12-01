from outcome_support import CFG, T0, D, candles, cfg, close, funding, intent

from desk.scoring.outcomes import score_intent


def _score(i=None, c=None, fund=None, spread="0", config=None):
    return score_intent(
        i or intent(),
        T0,
        c if c is not None else candles({15: {"close": "102"}}),
        funding() if fund is None else fund,
        D(spread),
        config or cfg(),
    )


def test_market_long_enters_at_the_next_open_and_exits_at_the_horizon_close() -> None:
    out = _score()
    assert (out.status, out.filled, out.net_bps, out.hit) == ("scored", True, D(200), True)
    assert out.details["entry_px"] == "100"
    assert out.details["exit_reason"] == "horizon"
    assert out.details["exit_px"] == "102"


def test_market_short_profits_when_price_falls() -> None:
    out = _score(intent("sell"), candles({15: {"close": "98"}}))
    assert (out.net_bps, out.hit) == (D(200), True)


def test_a_losing_trade_is_not_a_hit() -> None:
    out = _score(c=candles({15: {"close": "99"}}))
    assert (out.net_bps, out.hit) == (D(-100), False)


def test_half_the_spread_is_paid_on_a_market_entry_and_a_market_exit() -> None:
    out = _score(spread="10")
    entry = D(100) * (1 + D("0.0005"))
    exit_ = D(102) * (1 - D("0.0005"))
    assert D(out.details["entry_px"]) == entry
    assert close(out.net_bps, (exit_ - entry) / entry * 10_000)


def test_a_short_pays_the_spread_in_its_own_direction() -> None:
    out = _score(intent("sell"), candles({15: {"close": "98"}}), spread="10")
    entry = D(100) * (1 - D("0.0005"))
    exit_ = D(98) * (1 + D("0.0005"))
    assert close(out.net_bps, (entry - exit_) / entry * 10_000)


def test_fees_come_from_config_taker_on_market_entry_and_horizon_exit() -> None:
    assert _score(config=cfg(maker="1", taker="2")).net_bps == D(200) - D(4)


def test_a_zero_net_trade_is_not_a_hit() -> None:
    out = _score(c=candles())
    assert (out.net_bps, out.hit) == (D(0), False)


def test_the_shipped_config_charges_standard_account_fees_of_zero() -> None:
    assert (CFG.fee_bps.maker, CFG.fee_bps.taker, CFG.horizon_h) == (D(0), D(0), 4)
    assert _score(config=CFG).net_bps == D(200)


def test_candles_before_the_decision_never_influence_the_score() -> None:
    early = candles(
        {0: {"low": "1", "high": "1000", "open": "1", "close": "1000"}}, n=1, start=T0.replace(hour=11)
    )
    assert _score(c=[*early, *candles({15: {"close": "102"}})]).net_bps == D(200)


def test_a_candle_that_closes_after_the_horizon_is_not_used_for_the_exit() -> None:
    extra = candles({0: {"close": "500", "high": "500"}}, n=1, start=T0.replace(hour=16))
    assert _score(c=[*candles({15: {"close": "102"}}), *extra]).net_bps == D(200)


def test_the_horizon_comes_from_config() -> None:
    out = _score(c=candles({3: {"close": "101"}}, n=4), fund=funding(hours=(13,)), config=cfg(horizon_h=1))
    assert out.net_bps == D(100)
    assert out.details["exit_ts"] == T0.replace(hour=13).isoformat()
