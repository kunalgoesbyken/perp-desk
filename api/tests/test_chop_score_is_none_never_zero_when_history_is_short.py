from datetime import timedelta

import pytest
from chop_support import AS_OF, CFG, HOURS, D, flat_oi, funding_at, hourly

from desk.signals.chop import chop_score

STRONG = funding_at(116, 2, 2)


def _run(funding, oi, as_of=AS_OF):
    return chop_score(funding, oi, as_of, CFG)


def _assert_insufficient(out) -> None:
    assert out.status == "insufficient_history"
    assert out.score is None
    assert out.funding_pct is None
    assert "insufficient_history" in out.explain


def test_empty_inputs_are_insufficient_not_zero() -> None:
    _assert_insufficient(_run([], []))


def test_ten_percent_missing_funding_is_exactly_enough() -> None:
    funding = hourly(STRONG)
    kept = [row for i, row in enumerate(funding) if i % 10 != 0 or i == len(funding) - 1]
    assert D(len(kept)) / HOURS == D("0.9")
    assert _run(kept, hourly(flat_oi(D("0.08")))).status == "ok"


def test_eleven_percent_missing_funding_is_insufficient() -> None:
    funding = hourly(STRONG)
    kept = funding[13:]
    assert D(len(kept)) / HOURS < D("0.9")
    _assert_insufficient(_run(kept, hourly(flat_oi(D("0.08")))))


def test_missing_oi_hours_are_insufficient_even_with_full_funding() -> None:
    oi = hourly(flat_oi(D("0.08")))[13:]
    _assert_insufficient(_run(hourly(STRONG), oi))


def test_zero_oi_a_day_ago_is_insufficient_instead_of_dividing_by_zero() -> None:
    oi = flat_oi(D("0.08"))
    oi[-25] = D(0)
    _assert_insufficient(_run(hourly(STRONG), hourly(oi)))


def test_missing_oi_point_a_day_ago_is_insufficient() -> None:
    oi = hourly(flat_oi(D("0.08")))
    gap = {i for i in range(len(oi) - 28, len(oi) - 22)}
    kept = [row for i, row in enumerate(oi) if i not in gap]
    assert D(len(kept)) / HOURS >= D("0.9")
    _assert_insufficient(_run(hourly(STRONG), kept))


def test_a_latest_funding_point_older_than_the_allowed_lag_is_insufficient() -> None:
    late = AS_OF + timedelta(hours=CFG.max_lag_h + 1)
    _assert_insufficient(_run(hourly(STRONG), hourly(flat_oi(D("0.08"))), late))


def test_a_latest_point_within_the_allowed_lag_is_still_current() -> None:
    late = AS_OF + timedelta(hours=CFG.max_lag_h)
    assert _run(hourly(STRONG), hourly(flat_oi(D("0.08"))), late).status == "ok"


def test_rows_after_as_of_are_ignored() -> None:
    funding = hourly(STRONG)
    oi = hourly(flat_oi(D("0.08")))
    baseline = _run(funding, oi)
    spike = [(AS_OF + timedelta(hours=h), D("9")) for h in range(1, 30)]
    polluted = _run([*funding, *spike], [*oi, *[(t, D(10**6)) for t, _ in spike]])
    assert polluted == baseline


def test_unsorted_and_duplicated_rows_give_the_same_answer_as_clean_ones() -> None:
    funding = hourly(STRONG)
    oi = hourly(flat_oi(D("0.08")))
    baseline = _run(funding, oi)
    assert _run([*reversed(funding), *funding], [*reversed(oi), *oi]) == baseline


def test_naive_as_of_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone"):
        _run(hourly(STRONG), hourly(flat_oi()), AS_OF.replace(tzinfo=None))
