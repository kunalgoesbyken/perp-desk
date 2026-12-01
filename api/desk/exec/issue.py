from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection

from desk import config
from desk.config import Network
from desk.data.marks import Mark, latest_mark
from desk.exec.equity import day_baseline
from desk.exec.venue import Issued, Venue
from desk.risk.gate import (
    ApprovalRequired,
    ApprovedOrder,
    GateRejected,
    GateResult,
    ProtectiveOrder,
    _approval_is_valid,
    approve,
    check,
    record,
)
from desk.risk.models import Approval, CheckResult, GateContext, OpenOrder, OrderRequest, Position
from desk.signals.chop import SIGNAL_NAME

ApprovalSource = Literal["ui", "chat_card", "cli"]
EXECUTOR = "executor"
BASELINE_CHECK = "daily_loss_baseline"


@dataclass(frozen=True)
class Snapshot:
    ctx: GateContext
    md_ts: datetime | None
    has_baseline: bool


def _age(mark: Mark | None, now: datetime) -> Decimal | None:
    if mark is None:
        return None
    return Decimal(str(max((now - mark.recv_ts).total_seconds(), 0)))


async def _chop_score(conn: AsyncConnection, symbol: str) -> int | None:
    row = await (
        await conn.execute(
            "select value from desk.signals where name = %s and symbol = %s and status = 'ok' "
            "order by as_of desc limit 1",
            (SIGNAL_NAME, symbol),
        )
    ).fetchone()
    return int(row["value"]) if row else None


async def _desk_state(conn: AsyncConnection, network: Network) -> dict:
    return await (
        await conn.execute("select locked, killed, mode from desk.desk_state where network = %s", (network,))
    ).fetchone()


async def snapshot(conn: AsyncConnection, venue: Venue, symbol: str, now: datetime) -> Snapshot:
    networks = config.networks()
    net = networks.networks[venue.network]
    state = await _desk_state(conn, venue.network)
    positions = await venue.positions()
    active = await venue.active_orders()
    account = await venue.account()
    baseline = await day_baseline(conn, venue.network, now)
    marks = {s: await venue.mark(s) for s in networks.symbols}
    refs = {s: await latest_mark(conn, networks.reference_network, s) for s in networks.symbols}
    ctx = GateContext(
        network=venue.network,
        limits=net.limits,
        force_approval=net.force_approval,
        locked=state["locked"],
        killed=state["killed"],
        mode=state["mode"],
        positions=tuple(Position(symbol=p.symbol, base=p.base) for p in positions.values()),
        open_orders=tuple(
            OpenOrder(symbol=o.symbol, side=o.side, size=o.remaining, reduce_only=o.reduce_only)
            for o in active
            if o.remaining > 0
        ),
        marks={s: m.px for s, m in marks.items() if m},
        ref_marks={s: m.px for s, m in refs.items() if m},
        mark_age_s=_age(marks.get(symbol), now),
        ref_mark_age_s=_age(refs.get(symbol), now),
        approval_max_age_s=config.gate().approval_max_age_s,
        equity=account.equity,
        daily_pnl=account.equity - baseline if baseline is not None else Decimal(0),
        chop_score=await _chop_score(conn, symbol),
        markets=await venue.meta(),
    )
    mark = marks.get(symbol)
    return Snapshot(ctx=ctx, md_ts=mark.recv_ts if mark else None, has_baseline=baseline is not None)


def _verdict(request: OrderRequest, snap: Snapshot) -> GateResult:
    result = check(request, snap.ctx)
    if snap.has_baseline or request.order_class != "opening":
        return result
    missing = CheckResult(
        BASELINE_CHECK,
        False,
        "none",
        "a day-start equity snapshot",
        "no equity baseline for today (UTC), so the daily loss cannot be measured",
    )
    return replace(result, checks=(*result.checks, missing))


def _require_approval(issued: Issued, ctx: GateContext, now: datetime) -> None:
    approval = issued.approval if isinstance(issued, ApprovedOrder) else None
    if approval is None:
        raise ApprovalRequired(f"{ctx.network} orders need a recorded approval")
    _approval_is_valid(approval, issued.audit_id, ctx, now)


async def issue(
    conn: AsyncConnection,
    venue: Venue,
    request: OrderRequest,
    subject: UUID,
    actor: str,
    now: datetime,
    approver: str | None = None,
    source: ApprovalSource = "cli",
) -> Issued:
    snap = await snapshot(conn, venue, request.symbol, now)
    result = _verdict(request, snap)
    audit_id = await record(conn, result, subject_type="order", subject_id=str(subject), actor=actor)
    if not result.passed:
        raise GateRejected(result.failed)
    if request.order_class == "protective":
        return ProtectiveOrder.build(result, request, snap.ctx, audit_id, actor, now)
    approval = (
        Approval(actor=approver, source=source, approved_at=now, audit_id=audit_id)
        if approver and result.requires_approval
        else None
    )
    return approve(result, request, snap.ctx, audit_id, now, approval)


async def recheck(
    conn: AsyncConnection, venue: Venue, issued: Issued, subject: UUID, now: datetime
) -> datetime | None:
    if not issued.is_fresh(now):
        raise GateRejected(("approved_order_ttl",))
    snap = await snapshot(conn, venue, issued.order.symbol, now)
    result = _verdict(issued.order, snap)
    await record(conn, result, subject_type="order", subject_id=str(subject), actor=EXECUTOR)
    if not result.passed:
        raise GateRejected(result.failed)
    if result.requires_approval:
        _require_approval(issued, snap.ctx, now)
    return snap.md_ts
