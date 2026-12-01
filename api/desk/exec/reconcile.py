from dataclasses import dataclass, field
from datetime import datetime

from desk.alerts import alert
from desk.exec import journal, monitor, protect
from desk.exec.equity import record_equity
from desk.exec.orders import LIVE_STATES
from desk.exec.submit import Executor
from desk.exec.venue import VenueRejected


@dataclass
class ReconcileReport:
    report_id: int | None
    applied: list[dict] = field(default_factory=list)
    diffs: list[dict] = field(default_factory=list)
    protection: dict[str, str] = field(default_factory=dict)


async def _unseen(ex: Executor, row: dict, next_nonce: int, now: datetime) -> tuple[bool, dict]:
    tx = await journal.latest_for_order(ex.conn, row["id"])
    record = monitor.plain(
        {
            "kind": "missing_at_venue",
            "order_id": row["id"],
            "client_order_index": row["client_order_index"],
            "local_state": row["state"],
            "tx_hash": tx["tx_hash"] if tx else None,
            "tx_nonce": tx["nonce"] if tx else None,
            "venue_next_nonce": next_nonce,
            "tx_expires_at": tx["expires_at"] if tx else None,
        }
    )
    if row["state"] != "submitted" or tx is None or now < tx["expires_at"]:
        return False, record
    status = await ex.venue.tx_status(tx["tx_hash"])
    if status != "unknown":
        return False, {**record, "tx_status": status}
    expired = {**record, "kind": "expired_unseen"}
    await journal.expire(ex.conn, ex.network, tx["tx_hash"], row["id"], "reconcile", expired)
    return True, expired


def _settled(row: dict, state: str, resends: int, error: str | None = None) -> dict:
    return monitor.plain(
        {
            "kind": "journal_settled",
            "order_id": row["order_id"],
            "client_order_index": row["client_order_index"],
            "tx_hash": row["tx_hash"],
            "nonce": row["nonce"],
            "journal_was": row["status"],
            "order_state": state,
            "resends": resends,
            "error": error,
        }
    )


async def _settle(ex: Executor) -> list[dict]:
    settled: list[dict] = []
    for row in await journal.stuck(ex.conn, ex.network, ex.venue.api_key_index):
        try:
            result = await ex.settle(row)
        except VenueRejected as err:
            settled.append(_settled(row, "rejected", 0, str(err)))
            continue
        settled.append(_settled(row, result.state, result.resends))
    return settled


async def _enforce_kill(ex: Executor) -> list[dict]:
    if not await journal.killed(ex.conn, ex.network):
        return []
    cancelled: list[dict] = []
    for o in await ex.venue.active_orders():
        if o.reduce_only:
            continue
        await ex.cancel(o.symbol, o.client_order_index)
        cancelled.append(
            monitor.plain(
                {
                    "kind": "kill_cancel",
                    "client_order_index": o.client_order_index,
                    "symbol": o.symbol,
                    "side": o.side,
                    "order_type": o.order_type,
                    "base": o.base,
                }
            )
        )
    return cancelled


async def _journal(ex: Executor) -> list[dict]:
    resolved: list[dict] = []
    for tx in await journal.unresolved(ex.conn, ex.network):
        status = await ex.venue.tx_status(tx["tx_hash"])
        if status == "unknown":
            continue
        settled = "failed" if status == "failed" else "confirmed"
        await journal.mark(ex.conn, ex.network, tx["tx_hash"], settled)
        resolved.append(
            {"kind": "journal", "tx_hash": tx["tx_hash"], "nonce": tx["nonce"], "status": settled}
        )
    return resolved


async def _unknown_venue_orders(ex: Executor) -> list[dict]:
    active = await ex.venue.active_orders()
    rows = await (
        await ex.conn.execute(
            "select client_order_index, state from desk.orders "
            "where network = %s and client_order_index = any(%s)",
            (ex.network, [o.client_order_index for o in active]),
        )
    ).fetchall()
    local = {r["client_order_index"]: r["state"] for r in rows}
    return [
        monitor.plain(
            {
                "kind": "venue_live_local_closed" if o.client_order_index in local else "unknown_venue_order",
                "local_state": local.get(o.client_order_index),
                "client_order_index": o.client_order_index,
                "venue_order_index": o.venue_order_index,
                "symbol": o.symbol,
                "side": o.side,
                "order_type": o.order_type,
                "base": o.base,
                "status": o.status,
            }
        )
        for o in active
        if local.get(o.client_order_index) not in LIVE_STATES
    ]


async def _positions(ex: Executor, now: datetime) -> list[dict]:
    venue = await ex.venue.positions()
    local = await monitor.local_bases(ex.conn, ex.network)
    async with ex.conn.transaction():
        for p in venue.values():
            await ex.conn.execute(
                "insert into desk.position_snapshots (network, ts, symbol, base, entry_px, mark, liq_px, "
                "upnl, funding_paid) values (%s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict do nothing",
                (ex.network, now, p.symbol, p.base, p.entry_px, p.mark, p.liq_px, p.upnl, p.funding_paid),
            )
    diffs = []
    for symbol in sorted(set(venue) | set(local)):
        venue_base = venue[symbol].base if symbol in venue else 0
        local_base = local.get(symbol, 0)
        if venue_base != local_base:
            diffs.append(
                monitor.plain(
                    {"kind": "position", "symbol": symbol, "local_base": local_base, "venue_base": venue_base}
                )
            )
    return diffs


async def _last_diffs(ex: Executor) -> list | None:
    row = await (
        await ex.conn.execute(
            "select diffs from desk.reconcile_reports where network = %s order by id desc limit 1",
            (ex.network,),
        )
    ).fetchone()
    return row["diffs"] if row else None


async def reconcile(ex: Executor, trigger: str, actor: str, *, quiet: bool = False) -> ReconcileReport:
    async with ex.locked():
        return await _reconcile(ex, trigger, actor, quiet)


async def _reconcile(ex: Executor, trigger: str, actor: str, quiet: bool) -> ReconcileReport:
    now = ex.now()
    await record_equity(ex.conn, ex.network, (await ex.venue.account()).equity, now)
    applied = await _settle(ex)
    applied += await _enforce_kill(ex)
    synced = await monitor.sync(ex.conn, ex.venue, "reconcile")
    applied += synced.applied
    diffs = list(synced.diffs)
    next_nonce = await ex.venue.next_nonce()
    for row in synced.missing:
        done, record = await _unseen(ex, row, next_nonce, now)
        (applied if done else diffs).append(record)
    applied += await _journal(ex)
    diffs += await _unknown_venue_orders(ex)
    diffs += await _positions(ex, now)
    report_id = None
    if not quiet or applied or diffs != await _last_diffs(ex):
        report_id = await monitor.report(ex.conn, ex.network, trigger, diffs, applied)
        if diffs:
            await alert(
                ex.conn, ex.network, "reconcile", "warn", f"reconcile {report_id}: {len(diffs)} difference(s)"
            )
    protection = await protect.watchdog(ex, actor)
    return ReconcileReport(report_id=report_id, applied=applied, diffs=diffs, protection=protection)
