from datetime import UTC, datetime, timedelta

import pytest
from order_support import make_order, snapshot

from desk.exec.orders import IllegalTransition, expire_unapproved, transition


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.mark.parametrize("approval", ["pending", "rejected", "expired"])
async def test_an_order_without_an_approval_cannot_be_submitted(db, approval) -> None:
    order_id = await make_order(db, "checked", approval)
    with pytest.raises(IllegalTransition, match="approval"):
        await transition(db, order_id, "submitted", "executor")
    after, events = await snapshot(db, order_id)
    assert (after["state"], events) == ("checked", [])


@pytest.mark.parametrize("approval", ["approved", "not_required"])
async def test_an_approved_or_exempt_order_can_be_submitted(db, approval) -> None:
    order_id = await make_order(db, "checked", approval)
    await transition(db, order_id, "submitted", "executor")
    assert (await snapshot(db, order_id))[0]["state"] == "submitted"


@pytest.mark.parametrize(
    ("target", "approval_after"),
    [("rejected", "rejected"), ("cancelled", "rejected"), ("expired", "expired")],
)
async def test_leaving_checked_with_a_pending_ticket_closes_the_ticket(db, target, approval_after) -> None:
    order_id = await make_order(db, "checked", "pending")
    await transition(db, order_id, target, "user")
    assert (await snapshot(db, order_id))[0]["approval_status"] == approval_after


async def test_an_approved_ticket_stays_approved_when_the_order_is_cancelled(db) -> None:
    order_id = await make_order(db, "checked", "approved")
    await transition(db, order_id, "cancelled", "user")
    assert (await snapshot(db, order_id))[0]["approval_status"] == "approved"


async def test_only_stale_pending_tickets_expire(db) -> None:
    old = await make_order(db, "checked", "pending", network="paper", age_s=901)
    fresh = await make_order(db, "checked", "pending", network="paper", age_s=10)
    approved = await make_order(db, "checked", "approved", network="paper", age_s=5000)
    other_network = await make_order(db, "checked", "pending", network="testnet", age_s=5000)
    submitted = await make_order(db, "submitted", "pending", network="paper", age_s=5000)

    expired = await expire_unapproved(db, "paper", ttl_s=900, now=_now())

    assert old in expired
    assert not {fresh, approved, other_network, submitted} & set(expired)
    assert (await snapshot(db, old))[0]["state"] == "expired"
    assert (await snapshot(db, old))[0]["approval_status"] == "expired"
    assert (await snapshot(db, fresh))[0]["state"] == "checked"
    assert (await snapshot(db, approved))[0]["state"] == "checked"
    assert (await snapshot(db, other_network))[0]["state"] == "checked"
    _, events = await snapshot(db, old)
    assert [(e["from_state"], e["to_state"], e["source"]) for e in events] == [
        ("checked", "expired", "approval_ttl")
    ]


async def test_a_ticket_expires_exactly_when_its_age_reaches_the_ttl(db) -> None:
    order_id = await make_order(db, "checked", "pending", network="paper")
    row, _ = await snapshot(db, order_id)
    ttl = timedelta(seconds=900)
    assert order_id not in await expire_unapproved(
        db, "paper", ttl_s=900, now=row["updated_at"] + ttl - timedelta(milliseconds=1)
    )
    assert order_id in await expire_unapproved(db, "paper", ttl_s=900, now=row["updated_at"] + ttl)


async def test_expiring_twice_does_nothing_the_second_time(db) -> None:
    order_id = await make_order(db, "checked", "pending", network="paper", age_s=2000)
    assert order_id in await expire_unapproved(db, "paper", ttl_s=900, now=_now())
    assert order_id not in await expire_unapproved(db, "paper", ttl_s=900, now=_now())
    assert len((await snapshot(db, order_id))[1]) == 1
