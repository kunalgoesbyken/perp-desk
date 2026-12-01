import json

import psycopg
import pytest
from gate_support import D, ctx, order, protective_order

from desk.risk.gate import check, record
from desk.risk.models import Position


async def test_a_passing_check_is_written_with_every_check_and_its_order_class(db) -> None:
    result = check(order(), ctx())
    audit_id = await record(db, result, subject_type="order", subject_id="o-1", actor="trader")
    row = await (await db.execute("select * from desk.gate_audit where id = %s", (audit_id,))).fetchone()
    assert audit_id > 0
    assert (row["network"], row["order_class"], row["passed"], row["actor"]) == (
        "testnet",
        "opening",
        True,
        "trader",
    )
    assert (row["subject_type"], row["subject_id"]) == ("order", "o-1")
    assert [c["name"] for c in row["checks"]][:3] == ["kill_switch", "network_unlocked", "symbol_allowlist"]
    assert len(row["checks"]) == 16


async def test_a_rejection_is_written_with_its_reason(db) -> None:
    result = check(order(), ctx(killed=True))
    audit_id = await record(db, result, subject_type="order", subject_id="o-2", actor="trader")
    row = await (
        await db.execute("select passed, checks from desk.gate_audit where id = %s", (audit_id,))
    ).fetchone()
    failed = [c for c in row["checks"] if not c["passed"]]
    assert row["passed"] is False
    assert [c["name"] for c in failed] == ["kill_switch"]
    assert "kill" in failed[0]["message"]
    json.dumps(row["checks"])


async def test_a_protective_decision_is_audited_with_its_actor(db) -> None:
    context = ctx(positions=(Position(symbol="BTC", base=D("0.002")),), killed=True)
    result = check(protective_order(), context)
    audit_id = await record(db, result, subject_type="order", subject_id="o-3", actor="killswitch")
    row = await (
        await db.execute("select order_class, actor from desk.gate_audit where id = %s", (audit_id,))
    ).fetchone()
    assert (row["order_class"], row["actor"]) == ("protective", "killswitch")


@pytest.mark.parametrize(
    "statement",
    ["update desk.gate_audit set passed = true where id = %s", "delete from desk.gate_audit where id = %s"],
)
async def test_an_audit_row_cannot_be_changed_or_removed(db, statement) -> None:
    audit_id = await record(db, check(order(), ctx()), subject_type="order", subject_id="o-4", actor="t")
    with pytest.raises(psycopg.errors.RaiseException):
        await db.execute(statement, (audit_id,))


async def test_every_decision_gets_its_own_row(db) -> None:
    first = await record(db, check(order(), ctx()), subject_type="order", subject_id="o-5", actor="t")
    second = await record(db, check(order(), ctx()), subject_type="order", subject_id="o-5", actor="t")
    assert second > first
