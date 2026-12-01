from datetime import datetime, timedelta
from uuid import UUID

from psycopg import AsyncConnection, sql
from psycopg.types.json import Jsonb

STATES = (
    "intent",
    "checked",
    "submitted",
    "acknowledged",
    "partially_filled",
    "filled",
    "cancelled",
    "rejected",
    "expired",
)

EDGES: dict[str, frozenset[str]] = {
    "intent": frozenset({"checked", "rejected", "cancelled"}),
    "checked": frozenset({"submitted", "rejected", "cancelled", "expired"}),
    "submitted": frozenset(
        {"acknowledged", "partially_filled", "filled", "rejected", "cancelled", "expired"}
    ),
    "acknowledged": frozenset({"partially_filled", "filled", "cancelled", "expired"}),
    "partially_filled": frozenset({"partially_filled", "filled", "cancelled", "expired"}),
    "filled": frozenset(),
    "cancelled": frozenset(),
    "rejected": frozenset(),
    "expired": frozenset(),
}

LIVE_STATES = ("submitted", "acknowledged", "partially_filled")
SUBMITTABLE_APPROVALS = frozenset({"not_required", "approved"})
CLOSED_APPROVAL = {"rejected": "rejected", "cancelled": "rejected", "expired": "expired"}
VENUE_FIELDS = frozenset({"venue_order_index", "filled_base", "avg_fill_px", "md_ts", "ack_ts", "latency_ms"})


class IllegalTransition(Exception):
    def __init__(self, from_state: str | None, to_state: str, reason: str = "") -> None:
        super().__init__(f"illegal transition {from_state} -> {to_state}{': ' + reason if reason else ''}")
        self.from_state = from_state
        self.to_state = to_state


class UnknownOrder(LookupError):
    pass


async def _event(
    conn: AsyncConnection, order_id: UUID, from_state: str, to_state: str, source: str, details: dict
) -> None:
    await conn.execute(
        "insert into desk.order_events (order_id, from_state, to_state, source, details) "
        "values (%s, %s, %s, %s, %s)",
        (order_id, from_state, to_state, source, Jsonb(details)),
    )


async def _apply(
    conn: AsyncConnection,
    row: dict,
    to_state: str,
    source: str,
    details: dict | None,
    fields: dict | None = None,
) -> None:
    from_state, approval = row["state"], row["approval_status"]
    if to_state not in EDGES[from_state]:
        raise IllegalTransition(from_state, to_state)
    if to_state == "submitted" and approval not in SUBMITTABLE_APPROVALS:
        raise IllegalTransition(from_state, to_state, f"approval is {approval}")
    unknown = set(fields or {}) - VENUE_FIELDS
    if unknown:
        raise ValueError(f"not a venue field: {sorted(unknown)}")
    if approval == "pending":
        approval = CLOSED_APPROVAL.get(to_state, approval)
    values = {"state": to_state, "approval_status": approval, **(fields or {})}
    columns = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in values)
    await conn.execute(
        sql.SQL("update desk.orders set {}, updated_at = now() where id = %s").format(columns),
        (*values.values(), row["id"]),
    )
    await _event(conn, row["id"], from_state, to_state, source, details or {})


async def transition(
    conn: AsyncConnection,
    order_id: UUID,
    to_state: str,
    source: str,
    details: dict | None = None,
    fields: dict | None = None,
) -> None:
    if to_state not in EDGES:
        raise IllegalTransition(None, to_state, "unknown state")
    async with conn.transaction():
        row = await (
            await conn.execute(
                "select id, state, approval_status from desk.orders where id = %s for update", (order_id,)
            )
        ).fetchone()
        if row is None:
            raise UnknownOrder(str(order_id))
        await _apply(conn, row, to_state, source, details, fields)


async def claim_approval(
    conn: AsyncConnection, order_id: UUID, actor: str, *, ttl_s: int, now: datetime
) -> bool:
    async with conn.transaction():
        row = await (
            await conn.execute(
                "update desk.orders set approval_status = 'approved', updated_at = now() "
                "where id = %s and state = 'checked' and approval_status = 'pending' and updated_at > %s "
                "returning id",
                (order_id, now - timedelta(seconds=ttl_s)),
            )
        ).fetchone()
        if row is None:
            return False
        approved = {"approval_status": "approved"}
        await _event(conn, order_id, "checked", "checked", f"approval:{actor}", approved)
        return True


async def expire_unapproved(conn: AsyncConnection, network: str, *, ttl_s: int, now: datetime) -> list[UUID]:
    cutoff = now - timedelta(seconds=ttl_s)
    candidates = await (
        await conn.execute(
            "select id from desk.orders where network = %s and state = 'checked' "
            "and approval_status = 'pending' and updated_at <= %s order by updated_at",
            (network, cutoff),
        )
    ).fetchall()
    await conn.rollback()
    expired: list[UUID] = []
    for candidate in candidates:
        async with conn.transaction():
            row = await (
                await conn.execute(
                    "select id, state, approval_status from desk.orders where id = %s "
                    "and state = 'checked' and approval_status = 'pending' and updated_at <= %s for update",
                    (candidate["id"], cutoff),
                )
            ).fetchone()
            if row is None:
                continue
            await _apply(conn, row, "expired", "approval_ttl", {"ttl_s": ttl_s})
            expired.append(row["id"])
    return expired
