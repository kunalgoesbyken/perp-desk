from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from order_support import make_order, snapshot

from desk.exec.orders import claim_approval


def _now() -> datetime:
    return datetime.now(UTC)


async def test_claiming_a_pending_ticket_approves_it_and_records_who(db) -> None:
    order_id = await make_order(db, "checked", "pending")
    assert await claim_approval(db, order_id, "kunal", ttl_s=900, now=_now())
    order, events = await snapshot(db, order_id)
    assert (order["state"], order["approval_status"]) == ("checked", "approved")
    assert [(e["from_state"], e["to_state"], e["source"]) for e in events] == [
        ("checked", "checked", "approval:kunal")
    ]
    assert events[0]["details"] == {"approval_status": "approved"}


async def test_the_second_claim_on_the_same_ticket_is_refused_and_writes_nothing(db) -> None:
    order_id = await make_order(db, "checked", "pending")
    assert await claim_approval(db, order_id, "alice", ttl_s=900, now=_now())
    assert not await claim_approval(db, order_id, "bob", ttl_s=900, now=_now())
    assert len((await snapshot(db, order_id))[1]) == 1


@pytest.mark.parametrize("approval", ["not_required", "approved", "rejected", "expired"])
async def test_only_pending_tickets_can_be_claimed(db, approval) -> None:
    order_id = await make_order(db, "checked", approval)
    assert not await claim_approval(db, order_id, "kunal", ttl_s=900, now=_now())
    assert (await snapshot(db, order_id))[0]["approval_status"] == approval


@pytest.mark.parametrize("state", ["intent", "submitted", "cancelled", "expired", "filled"])
async def test_a_pending_ticket_outside_checked_cannot_be_claimed(db, state) -> None:
    order_id = await make_order(db, state, "pending")
    assert not await claim_approval(db, order_id, "kunal", ttl_s=900, now=_now())


async def test_an_unknown_order_cannot_be_claimed(db) -> None:
    assert not await claim_approval(db, uuid4(), "kunal", ttl_s=900, now=_now())


async def test_a_ticket_older_than_the_ttl_cannot_be_approved_even_before_the_expiry_job_runs(db) -> None:
    order_id = await make_order(db, "checked", "pending", age_s=901)
    assert not await claim_approval(db, order_id, "kunal", ttl_s=900, now=_now())
    assert (await snapshot(db, order_id))[0]["approval_status"] == "pending"


async def test_a_ticket_inside_the_ttl_can_be_approved(db) -> None:
    order_id = await make_order(db, "checked", "pending", age_s=800)
    assert await claim_approval(db, order_id, "kunal", ttl_s=900, now=_now())


async def test_the_ttl_is_judged_against_the_supplied_clock(db) -> None:
    order_id = await make_order(db, "checked", "pending")
    row, _ = await snapshot(db, order_id)
    later = row["updated_at"] + timedelta(seconds=901)
    assert not await claim_approval(db, order_id, "kunal", ttl_s=900, now=later)
