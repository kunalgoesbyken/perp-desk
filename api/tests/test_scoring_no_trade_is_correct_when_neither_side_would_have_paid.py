import pytest
from outcome_support import T0, D, candles, cfg, funding

from desk.scoring.outcomes import score_no_trade


def _score(c, threshold="10", fund=None, spread="0", config=None):
    return score_no_trade(
        T0, c, funding() if fund is None else fund, D(spread), config or cfg(threshold=threshold)
    )


@pytest.mark.parametrize(
    ("close", "correct"),
    [("100.05", True), ("100.09", True), ("100.1", False), ("100.2", False), ("99.8", False)],
)
def test_the_call_is_correct_only_when_the_best_side_stays_under_the_threshold(close, correct) -> None:
    out = _score(candles({15: {"close": close}}))
    assert out.hit is correct
    assert out.status == "scored"


def test_the_threshold_is_strict_so_exactly_at_it_is_not_correct() -> None:
    out = _score(candles({15: {"close": "100.1"}}))
    assert (out.net_bps, out.hit) == (D(10), False)


def test_the_best_of_long_and_short_is_what_is_compared() -> None:
    out = _score(candles({15: {"close": "99"}}))
    assert out.net_bps == D(100)
    assert out.details["best_side"] == "sell"
    assert D(out.details["long_net_bps"]) == D(-100)
    assert D(out.details["short_net_bps"]) == D(100)


def test_costs_can_turn_a_missed_move_into_a_correct_no_trade() -> None:
    cs = candles({15: {"close": "100.2"}})
    assert _score(cs).hit is False
    assert _score(cs, spread="20").hit is True


def test_funding_is_charged_to_the_hypothetical_trade() -> None:
    cs = candles({15: {"close": "100.2"}})
    out = _score(cs, fund=funding("0.0001"))
    assert D(out.details["long_net_bps"]) == D(16)
    assert D(out.details["short_net_bps"]) == D(-16)


def test_the_threshold_comes_from_config() -> None:
    cs = candles({15: {"close": "100.2"}})
    assert _score(cs, threshold="25").hit is True
    assert _score(cs, threshold="15").hit is False


def test_missing_horizon_data_is_not_scored() -> None:
    out = _score(candles(n=8))
    assert (out.status, out.hit, out.net_bps) == ("no_data", None, None)


def test_a_gap_is_not_scored_even_for_a_no_trade() -> None:
    cs = candles()
    assert _score([*cs[:3], *cs[4:]]).status == "no_data"


def test_a_no_trade_is_never_counted_as_filled() -> None:
    assert _score(candles()).filled is False
