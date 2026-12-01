from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import structlog
from psycopg import AsyncConnection

from desk import config
from desk.db import held_lock
from desk.exec import journal
from desk.exec.issue import recheck
from desk.exec.monitor import report
from desk.exec.orders import transition
from desk.exec.units import UnitsError
from desk.exec.venue import INVALID_NONCE, Issued, SignedTx, Venue, VenueRejected, VenueTimeout
from desk.risk.gate import ApprovalInvalid, ApprovalRequired, ApprovedOrder, GateRejected, ProtectiveOrder
from desk.util import to_ms, utcnow

log = structlog.get_logger()


@dataclass(frozen=True)
class OrderRef:
    id: UUID
    client_order_index: int


@dataclass(frozen=True)
class Submitted:
    order_id: UUID
    client_order_index: int
    tx_hash: str
    state: str
    ack_ts: datetime | None
    latency_ms: int | None
    resends: int


GiveUp = Callable[[SignedTx, OrderRef, int, str], Awaitable[Submitted]]


def _latency_ms(ack_ts: datetime | None, md_ts: datetime | None) -> int | None:
    if ack_ts is None or md_ts is None:
        return None
    return to_ms((ack_ts - md_ts).total_seconds())


def _unacked(tx: SignedTx, order: OrderRef, state: str, resends: int) -> Submitted:
    return Submitted(order.id, order.client_order_index, tx.tx_hash, state, None, None, resends)


class Executor:
    def __init__(self, conn: AsyncConnection, venue: Venue, clock: Callable[[], datetime] = utcnow) -> None:
        if not conn.autocommit:
            raise ValueError(
                "the executor needs an autocommit connection: inside an open transaction every "
                "transaction block is a savepoint, nothing commits and now() stays frozen"
            )
        self.conn = conn
        self.venue = venue
        self.network = venue.network
        self._clock = clock
        self._cfg = config.execution()

    def now(self) -> datetime:
        return self._clock()

    @asynccontextmanager
    async def locked(self) -> AsyncIterator[None]:
        async with held_lock(self.conn, f"desk.exec:{self.network}"):
            yield

    async def set_leverage(self, order: ApprovedOrder) -> None:
        async with self.locked():
            await self.venue.set_leverage(order)

    async def cancel(self, symbol: str, client_order_index: int) -> None:
        async with self.locked():
            await self.venue.cancel(symbol, client_order_index)

    async def cancel_all(self) -> None:
        async with self.locked():
            await self.venue.cancel_all()

    async def submit(self, issued: Issued, order: OrderRef) -> Submitted:
        async with self.locked():
            now = self._clock()
            try:
                md_ts = await recheck(self.conn, self.venue, issued, order.id, now)
                nonce = await self.venue.next_nonce()
                tx = await self.venue.sign_place(issued, order.client_order_index, nonce, now)
            except (GateRejected, ApprovalRequired, ApprovalInvalid, UnitsError) as err:
                await transition(self.conn, order.id, "rejected", "executor", {"error": str(err)})
                raise
            protective = isinstance(issued, ProtectiveOrder)
            try:
                await journal.record_signed(
                    self.conn, self.network, tx, order.id, md_ts, protective=protective
                )
            except journal.Killed:
                await transition(self.conn, order.id, "cancelled", "kill_switch", {"tx_hash": tx.tx_hash})
                raise
            except journal.NonceInFlight as err:
                await transition(self.conn, order.id, "rejected", "executor", {"error": str(err)})
                raise
            return await self._send(tx, order, md_ts, protective)

    async def settle(self, row: dict) -> Submitted:
        tx = SignedTx(
            api_key_index=row["api_key_index"],
            nonce=row["nonce"],
            client_order_index=row["client_order_index"],
            tx_type=row["tx_type"],
            tx_info=row["tx_info"],
            tx_hash=row["tx_hash"],
            signed_at=row["signed_at"],
            expires_at=row["expires_at"],
        )
        order = OrderRef(row["order_id"], row["client_order_index"])
        async with self.locked():
            return await self._resolve(tx, order, row["md_ts"], False, self._expire)

    async def _send(
        self, tx: SignedTx, order: OrderRef, md_ts: datetime | None, protective: bool
    ) -> Submitted:
        sent_at = self._clock()
        try:
            ack_ts = await self.venue.send(tx)
        except VenueTimeout:
            log.warning("submit.timeout", tx_hash=tx.tx_hash, nonce=tx.nonce, order_id=str(order.id))
            return await self._resolve(tx, order, md_ts, protective)
        except VenueRejected as err:
            await self._failed(tx, order, err)
            raise
        return await self._acked(tx, order, ack_ts, md_ts, "sent", 0, sent_at)

    async def _acked(
        self,
        tx: SignedTx,
        order: OrderRef,
        ack_ts: datetime,
        md_ts: datetime | None,
        status: journal.JournalStatus,
        resends: int,
        sent_at: datetime | None,
    ) -> Submitted:
        latency = _latency_ms(ack_ts, md_ts)
        await journal.mark(self.conn, self.network, tx.tx_hash, status, sent_at=sent_at)
        await transition(
            self.conn,
            order.id,
            "acknowledged",
            "venue",
            {"tx_hash": tx.tx_hash, "resends": resends, "journal": status},
            {"ack_ts": ack_ts, "latency_ms": latency},
        )
        return Submitted(
            order.id, order.client_order_index, tx.tx_hash, "acknowledged", ack_ts, latency, resends
        )

    async def _failed(self, tx: SignedTx, order: OrderRef, err: VenueRejected) -> None:
        await journal.mark(self.conn, self.network, tx.tx_hash, "failed", error=str(err))
        await transition(self.conn, order.id, "rejected", "venue", {"code": err.code, "tx_hash": tx.tx_hash})

    async def _resolve(
        self,
        tx: SignedTx,
        order: OrderRef,
        md_ts: datetime | None,
        protective: bool,
        give_up: GiveUp | None = None,
    ) -> Submitted:
        give_up = give_up or self._leave_unknown
        resend_until = tx.signed_at + timedelta(seconds=self._cfg.resend_window_s)
        resends = 0
        try:
            while True:
                status = await self.venue.tx_status(tx.tx_hash)
                if status in ("executed", "pending"):
                    return await self._acked(tx, order, self._clock(), None, "confirmed", resends, None)
                if status == "failed":
                    err = VenueRejected("tx_failed", "the venue applied and failed the transaction")
                    await self._failed(tx, order, err)
                    raise err
                if await self.venue.next_nonce() != tx.nonce:
                    return await self._nonce_moved(tx, order, resends)
                if resends >= self._cfg.max_resends or self._clock() >= resend_until:
                    return await give_up(tx, order, resends, "resend window or attempts used up")
                if not protective and await journal.halted(self.conn, self.network):
                    return await give_up(tx, order, resends, "kill switch or network lock stopped resends")
                resends += 1
                log.warning("submit.resend", tx_hash=tx.tx_hash, nonce=tx.nonce, attempt=resends)
                sent_at = self._clock()
                try:
                    ack_ts = await self.venue.send(tx)
                except VenueTimeout:
                    continue
                except VenueRejected as err:
                    if err.code == INVALID_NONCE:
                        continue
                    await self._failed(tx, order, err)
                    raise
                return await self._acked(tx, order, ack_ts, md_ts, "sent", resends, sent_at)
        finally:
            await self.venue.refresh_nonce()

    async def _leave_unknown(self, tx: SignedTx, order: OrderRef, resends: int, reason: str) -> Submitted:
        await journal.mark(self.conn, self.network, tx.tx_hash, "unknown", error=reason)
        log.warning("submit.unresolved", tx_hash=tx.tx_hash, order_id=str(order.id), reason=reason)
        return _unacked(tx, order, "submitted", resends)

    async def _expire(self, tx: SignedTx, order: OrderRef, resends: int, reason: str) -> Submitted:
        record = {
            "kind": "unsent_expired",
            "reason": reason,
            "order_id": str(order.id),
            "client_order_index": order.client_order_index,
            "tx_hash": tx.tx_hash,
            "nonce": tx.nonce,
        }
        await journal.expire(self.conn, self.network, tx.tx_hash, order.id, "reconcile", record)
        log.warning("submit.expired_unsent", tx_hash=tx.tx_hash, order_id=str(order.id), reason=reason)
        return _unacked(tx, order, "expired", resends)

    async def _nonce_moved(self, tx: SignedTx, order: OrderRef, resends: int) -> Submitted:
        found = (await self.venue.orders_by_coi([order.client_order_index])).get(order.client_order_index)
        if found is not None:
            return await self._acked(tx, order, self._clock(), None, "confirmed", resends, None)
        record = {
            "kind": "submit_timeout_unseen",
            "order_id": str(order.id),
            "client_order_index": order.client_order_index,
            "tx_hash": tx.tx_hash,
            "nonce": tx.nonce,
        }
        await journal.expire(self.conn, self.network, tx.tx_hash, order.id, "executor", record)
        await report(self.conn, self.network, "submit_timeout", [record], [record])
        return _unacked(tx, order, "expired", resends)
