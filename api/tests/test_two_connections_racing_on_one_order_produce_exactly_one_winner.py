import asyncio
from datetime import UTC, datetime

import pytest
from order_support import make_order, snapshot

from desk.db import connect
from desk.exec.orders import IllegalTransition, claim_approval, transition


def _now() -> datetime:
    return datetime.now(UTC)


async def test_two_connections_submitting_the_same_order_get_one_winner(db_dsn) -> None:
    async with connect(db_dsn) as a, connect(db_dsn) as b:
        order_id = await make_order(a, "checked")
        results = await asyncio.gather(
            transition(a, order_id, "submitted", "executor-a"),
            transition(b, order_id, "submitted", "executor-b"),
            return_exceptions=True,
        )
        assert sum(r is None for r in results) == 1
        assert sum(isinstance(r, IllegalTransition) for r in results) == 1
        order, events = await snapshot(a, order_id)
        assert order["state"] == "submitted"
        assert len(events) == 1


async def test_a_transition_waits_for_the_row_lock_and_then_judges_the_new_state(db_dsn) -> None:
    async with connect(db_dsn) as holder, connect(db_dsn) as racer:
        order_id = await make_order(holder, "checked")
        async with holder.transaction():
            await holder.execute("select id from desk.orders where id = %s for update", (order_id,))
            task = asyncio.create_task(transition(racer, order_id, "submitted", "executor"))
            await asyncio.sleep(0.3)
            assert not task.done()
            await holder.execute("update desk.orders set state = 'submitted' where id = %s", (order_id,))
        with pytest.raises(IllegalTransition) as err:
            await task
        assert err.value.from_state == "submitted"
        _, events = await snapshot(holder, order_id)
        assert events == []


async def test_a_double_click_on_approve_approves_exactly_once(db_dsn) -> None:
    async with connect(db_dsn) as a, connect(db_dsn) as b:
        order_id = await make_order(a, "checked", "pending")
        results = await asyncio.gather(
            claim_approval(a, order_id, "alice", ttl_s=900, now=_now()),
            claim_approval(b, order_id, "bob", ttl_s=900, now=_now()),
        )
        assert sorted(results) == [False, True]
        order, events = await snapshot(a, order_id)
        assert order["approval_status"] == "approved"
        assert len(events) == 1
        assert events[0]["source"] in {"approval:alice", "approval:bob"}


async def test_many_simultaneous_approvals_still_approve_once(db_dsn) -> None:
    conns = []
    try:
        async with connect(db_dsn) as first:
            order_id = await make_order(first, "checked", "pending")
        for _ in range(8):
            ctx = connect(db_dsn)
            conns.append((ctx, await ctx.__aenter__()))
        results = await asyncio.gather(
            *(
                claim_approval(c, order_id, f"user{i}", ttl_s=900, now=_now())
                for i, (_, c) in enumerate(conns)
            )
        )
        assert results.count(True) == 1
    finally:
        for ctx, _ in conns:
            await ctx.__aexit__(None, None, None)


async def test_an_order_approved_by_the_claim_can_then_be_submitted(db) -> None:
    order_id = await make_order(db, "checked", "pending")
    assert await claim_approval(db, order_id, "kunal", ttl_s=900, now=_now())
    await transition(db, order_id, "submitted", "executor")
    assert (await snapshot(db, order_id))[0]["state"] == "submitted"
