from datetime import timedelta

from outcome_support import T0, D, candles, cfg, funding, intent

from desk.scoring.outcomes import score_intent


def _score(i=None, c=None, fund=None, config=None):
    return score_intent(
        i or intent(),
        T0,
        candles() if c is None else c,
        funding() if fund is None else fund,
        D(0),
        config or cfg(),
    )


def test_a_long_pays_positive_funding_for_every_settlement_it_holds_through() -> None:
    out = _score(fund=funding("0.0001"))
    assert out.net_bps == D(-4)
    assert D(out.details["funding_bps"]) == D(4)


def test_a_short_earns_positive_funding() -> None:
    assert _score(intent("sell"), fund=funding("0.0001")).net_bps == D(4)


def test_negative_funding_reverses_both_sides() -> None:
    assert _score(fund=funding("-0.0001")).net_bps == D(4)
    assert _score(intent("sell"), fund=funding("-0.0001")).net_bps == D(-4)


def test_settlements_are_summed_as_listed_not_averaged() -> None:
    rates = [("0.0001", 13), ("0.0003", 14), ("0.0000", 15), ("-0.0002", 16)]
    fund = [(T0.replace(hour=h), D(r)) for r, h in rates]
    assert _score(fund=fund).net_bps == D(-2)


def test_a_settlement_at_the_entry_instant_is_not_paid_and_one_at_the_exit_instant_is() -> None:
    fund = [(T0, D("0.01")), *funding("0.0001")]
    assert _score(fund=fund).net_bps == D(-4)


def test_rows_outside_the_holding_window_are_ignored() -> None:
    fund = [*funding("0.0001"), (T0.replace(hour=17), D("0.5")), (T0 - timedelta(hours=1), D("0.5"))]
    assert _score(fund=fund).net_bps == D(-4)


def test_only_the_hours_actually_held_are_charged_when_a_stop_hits_early() -> None:
    long = intent("buy", stop_loss="95", take_profit="110")
    out = _score(long, candles({5: {"low": "95"}}), fund=funding("0.0001", hours=(13,)))
    assert D(out.details["funding_bps"]) == D(1)


def test_a_missing_settlement_makes_the_outcome_unscorable_not_cheaper() -> None:
    out = _score(fund=funding("0.0001", hours=(13, 14, 16)))
    assert (out.status, out.net_bps, out.hit) == ("no_data", None, None)
    assert out.details["reason"] == "funding"


def test_no_funding_rows_at_all_is_unscorable() -> None:
    assert _score(fund=[]).status == "no_data"


def test_candles_that_stop_short_of_the_horizon_are_not_scored_yet() -> None:
    out = _score(c=candles(n=10))
    assert (out.status, out.details["reason"]) == ("no_data", "horizon_not_covered")


def test_a_gap_inside_the_window_is_not_scored() -> None:
    cs = candles()
    out = _score(c=[*cs[:5], *cs[6:]])
    assert (out.status, out.details["reason"]) == ("no_data", "gap")


def test_a_missing_first_candle_is_not_scored() -> None:
    out = _score(c=candles()[1:])
    assert (out.status, out.details["reason"]) == ("no_data", "gap")


def test_no_candles_at_all_is_not_scored() -> None:
    assert _score(c=[]).status == "no_data"


def test_a_stop_hit_before_a_later_gap_is_still_scorable_only_if_the_series_is_whole() -> None:
    long = intent("buy", stop_loss="95", take_profit="110")
    cs = candles({2: {"low": "95"}})
    assert _score(long, [*cs[:8], *cs[9:]]).status == "no_data"


def test_naive_timestamps_are_refused() -> None:
    import pytest

    with pytest.raises(ValueError, match="timezone"):
        score_intent(intent(), T0.replace(tzinfo=None), candles(), funding(), D(0), cfg())
