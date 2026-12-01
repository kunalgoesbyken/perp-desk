import copy
import pickle
from dataclasses import replace

import pytest
from gate_support import NOW, D, ctx, order, protective_order

from desk.risk.gate import (
    ApprovalRequired,
    ApprovedOrder,
    GateRejected,
    GateResult,
    ProtectiveOrder,
    approve,
    check,
)
from desk.risk.models import Approval, CheckResult, Position

AUTO = {"mode": "auto"}
HELD = (Position(symbol="BTC", base=D("0.002")),)


def _approved(**ctx_changes) -> ApprovedOrder:
    context = ctx(**{**AUTO, **ctx_changes})
    return approve(check(order(), context), order(), context, 7, NOW)


def test_a_passing_check_becomes_an_approved_order_carrying_the_audit_id() -> None:
    approved = _approved()
    assert approved.order == order()
    assert approved.audit_id == 7
    assert approved.approval is None


def test_approved_order_cannot_be_constructed_directly() -> None:
    with pytest.raises(TypeError):
        ApprovedOrder(order=order(), audit_id=1, issued_at=NOW, ttl_s=30, approval=None)
    with pytest.raises(TypeError):
        ApprovedOrder(_token=object(), order=order(), audit_id=1, issued_at=NOW, ttl_s=30, approval=None)


def test_protective_order_cannot_be_constructed_directly() -> None:
    with pytest.raises(TypeError):
        ProtectiveOrder(order=protective_order(), audit_id=1, issued_at=NOW, ttl_s=30, actor="x")
    with pytest.raises(TypeError):
        ProtectiveOrder(
            _token=object(), order=protective_order(), audit_id=1, issued_at=NOW, ttl_s=30, actor="x"
        )


def test_an_approved_order_cannot_be_copied_mutated_or_pickled_into_a_forgery() -> None:
    approved = _approved()
    with pytest.raises(AttributeError):
        approved.audit_id = 99
    with pytest.raises(AttributeError):
        approved.order = order(size=D("5"))
    with pytest.raises(Exception):  # noqa: B017
        copy.copy(approved)
    with pytest.raises(Exception):  # noqa: B017
        pickle.loads(pickle.dumps(approved))  # noqa: S301
    with pytest.raises(TypeError):
        replace(approved, audit_id=1)


def test_a_failed_check_never_becomes_an_approved_order() -> None:
    context = ctx(**AUTO, killed=True)
    result = check(order(), context)
    with pytest.raises(GateRejected, match="kill_switch"):
        approve(result, order(), context, 1, NOW)


def test_a_hand_built_all_green_result_cannot_launder_a_failing_order() -> None:
    context = ctx(**AUTO, killed=True)
    honest = check(order(), context)
    forged = GateResult(
        order=order(),
        checks=tuple(CheckResult(c.name, True, c.observed, c.limit, "ok") for c in honest.checks),
        requires_approval=False,
    )
    assert forged.passed
    with pytest.raises(GateRejected):
        approve(forged, order(), context, 1, NOW)


def test_a_result_for_another_order_cannot_approve_this_one() -> None:
    context = ctx(**AUTO)
    other = check(order(size=D("0.001")), context)
    with pytest.raises(ValueError, match="another order"):
        approve(other, order(), context, 1, NOW)


def test_a_result_checked_against_another_context_cannot_be_reused() -> None:
    result = check(order(), ctx(**AUTO))
    with pytest.raises(GateRejected):
        approve(result, order(), ctx(**AUTO, killed=True), 1, NOW)


def test_the_audited_decision_must_be_the_one_that_is_acted_on() -> None:
    audited = check(order(), ctx(**AUTO))
    with pytest.raises(GateRejected, match="result_mismatch"):
        approve(audited, order(), ctx(**AUTO, equity=D("2000")), 1, NOW)


def test_approval_mode_needs_a_recorded_approval_and_keeps_it_on_the_order() -> None:
    context = ctx()
    result = check(order(), context)
    with pytest.raises(ApprovalRequired):
        approve(result, order(), context, 1, NOW)
    approval = Approval(actor="kunal", source="ui", approved_at=NOW, audit_id=1)
    approved = approve(result, order(), context, 1, NOW, approval)
    assert approved.approval == approval


@pytest.mark.parametrize("audit_id", [0, -1])
def test_an_unrecorded_decision_cannot_be_approved(audit_id) -> None:
    context = ctx(**AUTO)
    with pytest.raises(ValueError, match="audit"):
        approve(check(order(), context), order(), context, audit_id, NOW)


def test_protective_build_issues_an_order_that_skips_the_kill_switch_and_records_the_actor() -> None:
    context = ctx(positions=HELD, killed=True)
    request = protective_order()
    protective = ProtectiveOrder.build(check(request, context), request, context, 5, "watchdog", NOW)
    assert (protective.order, protective.audit_id, protective.actor) == (request, 5, "watchdog")


def test_protective_build_refuses_orders_that_could_open_or_grow_a_position() -> None:
    context = ctx(positions=HELD)
    for request in (protective_order(size=D("0.003")), protective_order(side="buy")):
        with pytest.raises(GateRejected, match="reduce_only_valid"):
            ProtectiveOrder.build(check(request, context), request, context, 5, "watchdog", NOW)
    with pytest.raises(GateRejected):
        ProtectiveOrder.build(check(protective_order(), ctx()), protective_order(), ctx(), 5, "w", NOW)


def test_protective_build_requires_the_protective_class_and_an_actor() -> None:
    context = ctx(positions=HELD)
    opening = check(order(), context)
    with pytest.raises(ValueError, match="protective"):
        ProtectiveOrder.build(opening, order(), context, 5, "watchdog", NOW)
    request = protective_order()
    with pytest.raises(ValueError, match="actor"):
        ProtectiveOrder.build(check(request, context), request, context, 5, " ", NOW)


def test_approve_refuses_protective_orders_so_there_is_one_door_per_class() -> None:
    context = ctx(positions=HELD)
    request = protective_order()
    with pytest.raises(ValueError, match="ProtectiveOrder.build"):
        approve(check(request, context), request, context, 1, NOW)
