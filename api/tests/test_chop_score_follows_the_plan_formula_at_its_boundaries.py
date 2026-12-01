import pytest
from chop_support import AS_OF, CFG, HOURS, D, flat_oi, funding_at, hourly

from desk import config
from desk.signals.chop import chop_score


def test_shipped_config_scores_a_full_thirty_day_window() -> None:
    cfg = config.chop()
    assert (cfg.window_days, cfg.funding_extreme_floor, cfg.min_coverage) == (30, D("0.6"), D("0.9"))
    n = cfg.window_days * 24
    funding = [D("0.0001")] * (n - 1) + [D("0.0005")]
    oi = [D(100)] * (n - 1) + [D(108)]
    out = chop_score(hourly(funding), hourly(oi), AS_OF, cfg)
    assert (out.status, out.score) == ("ok", 100)


def _score(funding, oi, as_of=AS_OF):
    return chop_score(hourly(funding, as_of), hourly(oi, as_of), as_of, CFG)


def test_funding_at_the_80th_percentile_is_not_extreme() -> None:
    out = _score(funding_at(95, 2, 23), flat_oi(D("0.08")))
    assert out.funding_pct == D("0.8")
    assert out.extreme == 0
    assert out.score == 0
    assert out.status == "ok"


def test_funding_at_the_97_5th_percentile_is_fully_extreme() -> None:
    out = _score(funding_at(116, 2, 2), flat_oi(D("0.08")))
    assert out.funding_pct == D("0.975")
    assert out.extreme == 1
    assert out.score == 100


def test_funding_at_the_2_5th_percentile_is_fully_extreme_on_the_short_side() -> None:
    out = _score(funding_at(2, 2, 116), flat_oi(D("0.08")))
    assert out.funding_pct == D("0.025")
    assert out.extreme == 1
    assert out.crowded_side == "short"


@pytest.mark.parametrize(
    ("rise", "climbing"),
    [("-0.05", 0), ("0", 0), ("0.04", "0.5"), ("0.08", 1), ("0.5", 1)],
)
def test_oi_rise_scales_linearly_to_the_full_rise_and_falling_oi_is_zero(rise, climbing) -> None:
    out = _score(funding_at(116, 2, 2), flat_oi(D(rise)))
    assert out.oi_rise == D(rise)
    assert out.climbing == D(climbing)
    assert out.score == round(100 * D(climbing))


def test_score_is_the_rounded_product_of_extreme_and_climbing() -> None:
    out = _score(funding_at(111, 2, 7), flat_oi(D("0.03")))
    assert out.funding_pct == D(112) / D(120)
    assert out.score == 29


def test_halves_round_up_not_to_even() -> None:
    out = _score(funding_at(116, 2, 2), flat_oi(D("0.0004")))
    assert out.climbing == D("0.005")
    assert out.score == 1


def test_crowded_side_follows_funding_against_the_window_median() -> None:
    assert _score(funding_at(116, 2, 2), flat_oi()).crowded_side == "long"
    assert _score(funding_at(2, 2, 116), flat_oi()).crowded_side == "short"


def test_funding_equal_to_the_median_has_no_crowded_side() -> None:
    out = _score([D("0.0001")] * HOURS, flat_oi(D("0.08")))
    assert out.crowded_side is None


def test_all_equal_funding_at_the_clamp_scores_zero_without_blowing_up() -> None:
    out = _score([D("0.0005")] * HOURS, flat_oi(D("0.08")))
    assert (out.status, out.score, out.funding_pct, out.extreme) == ("ok", 0, D("0.5"), 0)


def test_explain_is_one_line_with_the_numbers_an_agent_needs() -> None:
    out = _score(funding_at(116, 2, 2), flat_oi(D("0.08")))
    assert "\n" not in out.explain
    assert "100" in out.explain
    assert "97.5" in out.explain
    assert "8.0%" in out.explain
    assert "long" in out.explain


def test_details_serialise_every_component_for_the_signals_table() -> None:
    details = _score(funding_at(116, 2, 2), flat_oi(D("0.08"))).details()
    assert set(details) >= {"funding_pct", "extreme", "oi_rise", "climbing", "crowded_side", "explain"}
    assert all(isinstance(v, str | None) for v in details.values())
