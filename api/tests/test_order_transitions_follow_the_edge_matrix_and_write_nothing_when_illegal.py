from uuid import uuid4

import psycopg
import pytest
from order_support import LEGAL, STATES, make_order, snapshot

from desk.exec import orders
from desk.exec.orders import IllegalTransition, UnknownOrder, transition

PAIRS = [(a, b) for a in STATES for b in STATES]


def test_the_states_are_the_nine_the_brief_lists() -> None:
    assert set(orders.STATES) == set(STATES)
    assert len(STATES) == 9


@pytest.mark.parametrize(("start", "target"), PAIRS)
async def test_every_edge_of_the_matrix_is_legal_or_writes_nothing(db, start, target) -> None:
    order_id = await make_order(db, start)
    before, _ = await snapshot(db, order_id)
    if target in LEGAL[start]:
        await transition(db, order_id, target, "test", {"why": "matrix"})
        after, events = await snapshot(db, order_id)
        assert after["state"] == target
        assert after["updated_at"] > before["updated_at"]
        assert [(e["from_state"], e["to_state"], e["source"], e["details"]) for e in events] == [
            (start, target, "test", {"why": "matrix"})
        ]
    else:
        with pytest.raises(IllegalTransition) as err:
            await transition(db, order_id, target, "test")
        assert (err.value.from_state, err.value.to_state) == (start, target)
        after, events = await snapshot(db, order_id)
        assert after == before
        assert events == []


async def test_an_unknown_order_is_reported_not_ignored(db) -> None:
    with pytest.raises(UnknownOrder):
        await transition(db, uuid4(), "checked", "test")


async def test_an_unknown_target_state_is_an_illegal_transition_not_a_sql_error(db) -> None:
    order_id = await make_order(db, "intent")
    with pytest.raises(IllegalTransition):
        await transition(db, order_id, "teleported", "test")
    after, events = await snapshot(db, order_id)
    assert after["state"] == "intent"
    assert events == []


async def test_the_walk_from_intent_to_filled_leaves_one_event_per_step(db) -> None:
    order_id = await make_order(db, "intent")
    for step in ("checked", "submitted", "acknowledged", "partially_filled", "partially_filled", "filled"):
        await transition(db, order_id, step, "executor")
    _, events = await snapshot(db, order_id)
    assert [(e["from_state"], e["to_state"]) for e in events] == [
        ("intent", "checked"),
        ("checked", "submitted"),
        ("submitted", "acknowledged"),
        ("acknowledged", "partially_filled"),
        ("partially_filled", "partially_filled"),
        ("partially_filled", "filled"),
    ]


async def test_the_events_table_stays_append_only(db) -> None:
    order_id = await make_order(db, "intent")
    await transition(db, order_id, "checked", "test")
    with pytest.raises(psycopg.errors.RaiseException):
        await db.execute("update desk.order_events set source = 'x' where order_id = %s", (order_id,))
