from datetime import timedelta

import pytest
from gate_support import NOW, ctx, order

from desk import config
from desk.risk.gate import ApprovalInvalid, approve, check
from desk.risk.models import Approval

AUDIT = 41


def _approval(**changes) -> Approval:
    base = {"actor": "kunal", "source": "ui", "approved_at": NOW - timedelta(seconds=5), "audit_id": AUDIT}
    return Approval(**{**base, **changes})


def _approve(approval, context=None):
    context = context or ctx()
    return approve(check(order(), context), order(), context, AUDIT, NOW, approval)


def test_the_freshness_window_comes_from_desk_yaml() -> None:
    assert config.gate().approval_max_age_s > 0
    assert ctx().approval_max_age_s == config.gate().approval_max_age_s


def test_an_approval_for_this_decision_and_recent_is_accepted() -> None:
    assert _approve(_approval()).approval == _approval()


def test_an_approval_for_another_audit_row_is_refused() -> None:
    with pytest.raises(ApprovalInvalid, match="another gate decision"):
        _approve(_approval(audit_id=AUDIT + 1))


def test_an_approval_from_the_future_is_refused() -> None:
    with pytest.raises(ApprovalInvalid, match="future"):
        _approve(_approval(approved_at=NOW + timedelta(seconds=1)))


def test_an_approval_exactly_at_the_max_age_is_accepted_and_one_millisecond_older_is_refused() -> None:
    limit = timedelta(seconds=ctx().approval_max_age_s)
    assert _approve(_approval(approved_at=NOW - limit))
    with pytest.raises(ApprovalInvalid, match="stale"):
        _approve(_approval(approved_at=NOW - limit - timedelta(milliseconds=1)))


def test_the_max_age_follows_the_context_not_a_constant() -> None:
    context = ctx(approval_max_age_s=2)
    with pytest.raises(ApprovalInvalid, match="stale"):
        _approve(_approval(approved_at=NOW - timedelta(seconds=3)), context)
    assert _approve(_approval(approved_at=NOW - timedelta(seconds=2)), context)


def test_an_unneeded_but_supplied_approval_is_still_validated() -> None:
    with pytest.raises(ApprovalInvalid):
        _approve(_approval(audit_id=1), ctx(mode="auto"))


def test_an_approval_needs_a_positive_audit_id() -> None:
    with pytest.raises(ValueError):
        _approval(audit_id=0)
