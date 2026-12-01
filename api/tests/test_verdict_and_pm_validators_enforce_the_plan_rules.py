import pytest
from pydantic import ValidationError

from desk.agents.schemas import (
    DebateTurn,
    NewsDigest,
    PMDecision,
    ResearchVerdict,
    RiskStance,
    RiskStances,
)


def _verdict(**over: object) -> dict:
    return {"stance": "none", "conviction": 0.2, "deciding_evidence": ["chop"], "rationale": "r", **over}


def test_none_verdict_below_the_ceiling_with_evidence_is_accepted() -> None:
    assert ResearchVerdict(**_verdict(conviction=0.349)).stance == "none"


@pytest.mark.parametrize(
    "over",
    [{"conviction": 0.35}, {"conviction": 0.9}, {"deciding_evidence": []}, {"stance": "flat"}, {"extra": 1}],
)
def test_invalid_verdicts_are_rejected(over: dict) -> None:
    with pytest.raises(ValidationError):
        ResearchVerdict(**_verdict(**over))


def test_a_long_verdict_needs_no_evidence_but_a_bounded_conviction() -> None:
    assert ResearchVerdict(**_verdict(stance="long", conviction=0.9, deciding_evidence=[])).conviction == 0.9
    with pytest.raises(ValidationError):
        ResearchVerdict(**_verdict(stance="long", conviction=1.1))


@pytest.mark.parametrize(
    ("action", "multiplier", "ok"),
    [
        ("approve", 1.0, True),
        ("reject", 0.0, True),
        ("resize", 0.5, True),
        ("resize", 1.0, True),
        ("resize", 0.0, False),
        ("resize", 1.4, False),
        ("approve", 1.4, False),
    ],
)
def test_pm_decision_resize_must_shrink(action: str, multiplier: float, ok: bool) -> None:
    build = lambda: PMDecision(action=action, size_multiplier=multiplier, rationale="r")  # noqa: E731
    if ok:
        assert build().action == action
    else:
        with pytest.raises(ValidationError):
            build()


def test_risk_stances_need_all_three_voices() -> None:
    stance = {"size_multiplier": 0.5, "concerns": ["gap risk"]}
    assert RiskStances(aggressive=stance, neutral=stance, conservative=stance).neutral == RiskStance(**stance)
    with pytest.raises(ValidationError):
        RiskStances(aggressive=stance, neutral=stance)


def test_news_sentiment_is_an_enum_and_strings_are_capped() -> None:
    ok = {"sentiment": "bullish", "event_risk": "none", "themes": ["etf"], "summary": "s"}
    assert NewsDigest(**ok).sentiment == "bullish"
    with pytest.raises(ValidationError):
        NewsDigest(**{**ok, "sentiment": "to the moon"})
    with pytest.raises(ValidationError):
        NewsDigest(**{**ok, "summary": "x" * 401})


def test_debate_turn_conviction_is_bounded() -> None:
    turn = {"side": "bull", "argument": "a", "conviction": 0.5, "concede": False}
    assert DebateTurn(**turn).concede is False
    with pytest.raises(ValidationError):
        DebateTurn(**{**turn, "conviction": 1.2})
