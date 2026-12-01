import hashlib
import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from desk import config
from desk.config import Network
from desk.data.marks import Mark, funding_rate, latest_mark, latest_touch, marks_between
from desk.exec import paper_engine as engine
from desk.exec.units import MarketMeta, Side, closing_side, scale_order
from desk.exec.venue import (
    INVALID_NONCE,
    Account,
    Fill,
    FillPage,
    Issued,
    SignedTx,
    TxStatus,
    VenueOrder,
    VenuePosition,
    VenueRejected,
    require_issued,
)
from desk.risk.gate import ApprovedOrder
from desk.risk.models import TRIGGER_TYPES

TX_CREATE_ORDER = 14
HOUR = timedelta(hours=1)
LIVE = ("open", "pending")


def utcnow() -> datetime:
    return datetime.now(UTC)


def _floor_hour(value: datetime) -> datetime:
    return value.replace(minute=0, second=0, microsecond=0)


def _digest(info: str) -> str:
    return hashlib.sha256(info.encode()).hexdigest()


def _unscale(value: int | None, decimals: int) -> Decimal | None:
    return None if value is None else Decimal(value).scaleb(-decimals)


def _venue_order(row: dict) -> VenueOrder:
    return VenueOrder(
        client_order_index=row["client_order_index"],
        venue_order_index=row["venue_order_index"],
        symbol=row["symbol"],
        side=row["side"],
        order_type=row["order_type"],
        reduce_only=row["reduce_only"],
        base=row["base"],
        filled_base=row["filled_base"],
        avg_fill_px=row["avg_fill_px"],
        price=row["price"],
        trigger_price=row["trigger_price"],
        status=row["status"],
        expires_at=row["expires_at"],
    )


class PaperVenue:
    network: Network = "paper"

    def __init__(
        self, pool: AsyncConnectionPool, api_key_index: int, clock: Callable[[], datetime] = utcnow
    ) -> None:
        self.api_key_index = api_key_index
        self._pool = pool
        self._clock = clock
        self._cfg = config.paper()
        self._exec = config.execution()
        self._source = config.networks().networks["paper"].price_source
        self._meta = {
            symbol: MarketMeta(symbol=symbol, **m.model_dump(exclude={"maintenance_margin_fraction"}))
            for symbol, m in self._cfg.markets.items()
        }

    async def meta(self) -> dict[str, MarketMeta]:
        return dict(self._meta)

    async def mark(self, symbol: str) -> Mark | None:
        async with self._pool.connection() as conn:
            return await latest_mark(conn, self._source, symbol)

    async def set_leverage(self, order: ApprovedOrder) -> None:
        request = require_issued(order, self._clock()).order
        async with self._state() as (conn, _):
            position = await self._position(conn, request.symbol)
            await self._save_position(conn, replace(position, leverage=request.leverage))

    async def next_nonce(self) -> int:
        async with self._pool.connection() as conn:
            return await self._nonce(conn, self.api_key_index)

    async def refresh_nonce(self) -> None:
        return None

    async def sign_place(self, order: Issued, client_order_index: int, nonce: int, now: datetime) -> SignedTx:
        request = require_issued(order, now).order
        meta = self._meta[request.symbol]
        scaled = scale_order(
            meta,
            size=request.size,
            side=request.side,
            price=request.price,
            order_type=request.order_type,
            trigger_price=request.trigger_price,
        )
        resting = request.order_type in TRIGGER_TYPES or request.tif != "ioc"
        order_expiry = now + timedelta(days=self._exec.order_expiry_days) if resting else None
        tx_expiry = now + timedelta(seconds=self._exec.signed_tx_ttl_s)
        payload = {
            "api_key_index": self.api_key_index,
            "nonce": nonce,
            "client_order_index": client_order_index,
            "symbol": request.symbol,
            "market_index": meta.market_index,
            "side": request.side,
            "order_type": request.order_type,
            "tif": request.tif,
            "reduce_only": request.reduce_only,
            "base_amount": scaled.base_amount,
            "price": scaled.price,
            "trigger_price": scaled.trigger_price,
            "order_expiry": order_expiry.isoformat() if order_expiry else None,
            "tx_expiry": tx_expiry.isoformat(),
        }
        info = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return SignedTx(
            api_key_index=self.api_key_index,
            nonce=nonce,
            client_order_index=client_order_index,
            tx_type=TX_CREATE_ORDER,
            tx_info=info,
            tx_hash=_digest(info),
            signed_at=now,
            expires_at=tx_expiry,
        )

    async def send(self, tx: SignedTx) -> datetime:
        async with self._state() as (conn, now):
            if _digest(tx.tx_info) != tx.tx_hash:
                raise VenueRejected("bad_signature", "tx_hash does not match tx_info")
            payload = json.loads(tx.tx_info)
            if now >= datetime.fromisoformat(payload["tx_expiry"]):
                raise VenueRejected("expired", "signed transaction has expired")
            expected = await self._nonce(conn, payload["api_key_index"])
            if payload["nonce"] != expected:
                raise VenueRejected(INVALID_NONCE, f"expected nonce {expected}")
            await conn.execute(
                "update paper.nonces set next_nonce = next_nonce + 1 where api_key_index = %s",
                (payload["api_key_index"],),
            )
            error = await self._place(conn, payload, now)
            await conn.execute(
                "insert into paper.txs (tx_hash, api_key_index, nonce, tx_info, status, error) "
                "values (%s, %s, %s, %s, %s, %s)",
                (
                    tx.tx_hash,
                    payload["api_key_index"],
                    payload["nonce"],
                    tx.tx_info,
                    "failed" if error else "executed",
                    error,
                ),
            )
        return self._clock()

    async def tx_status(self, tx_hash: str) -> TxStatus:
        async with self._pool.connection() as conn:
            row = await (
                await conn.execute("select status from paper.txs where tx_hash = %s", (tx_hash,))
            ).fetchone()
        return row["status"] if row else "unknown"

    async def cancel(self, symbol: str, client_order_index: int) -> None:
        async with self._state() as (conn, now):
            await conn.execute(
                "update paper.orders set status = 'cancelled', reason = 'cancelled', updated_at = %s "
                "where client_order_index = %s and symbol = %s and status = any(%s)",
                (now, client_order_index, symbol, list(LIVE)),
            )

    async def cancel_all(self) -> None:
        async with self._state() as (conn, now):
            await conn.execute(
                "update paper.orders set status = 'cancelled', reason = 'cancel_all', updated_at = %s "
                "where status = any(%s)",
                (now, list(LIVE)),
            )

    async def orders_by_coi(self, cois: Sequence[int]) -> dict[int, VenueOrder]:
        async with self._state() as (conn, _):
            rows = await (
                await conn.execute(
                    "select * from paper.orders where client_order_index = any(%s)", (list(cois),)
                )
            ).fetchall()
        return {r["client_order_index"]: _venue_order(r) for r in rows}

    async def active_orders(self) -> list[VenueOrder]:
        async with self._state() as (conn, _):
            rows = await (
                await conn.execute(
                    "select * from paper.orders where status = any(%s) order by venue_order_index",
                    (list(LIVE),),
                )
            ).fetchall()
        return [_venue_order(r) for r in rows]

    async def positions(self) -> dict[str, VenuePosition]:
        async with self._state() as (conn, _):
            return await self._positions(conn)

    async def account(self) -> Account:
        async with self._state() as (conn, _):
            positions = await self._positions(conn)
            collateral = (await (await conn.execute("select collateral from paper.account")).fetchone())[
                "collateral"
            ]
        upnl = sum((p.upnl for p in positions.values()), engine.ZERO)
        margin = sum((p.margin for p in positions.values()), engine.ZERO)
        return Account(collateral=collateral, equity=collateral + upnl, available=collateral - margin)

    async def fills(self, cursor: str | None) -> FillPage:
        async with self._state() as (conn, _):
            rows = await (
                await conn.execute("select * from paper.fills where id > %s order by id", (int(cursor or 0),))
            ).fetchall()
        fills = tuple(
            Fill(
                trade_id=f"paper-{r['id']}",
                client_order_index=r["client_order_index"],
                symbol=r["symbol"],
                side=r["side"],
                base=r["base"],
                price=r["price"],
                fee=r["fee"],
                ts=r["ts"],
            )
            for r in rows
        )
        return FillPage(fills=fills, cursor=str(rows[-1]["id"]) if rows else cursor)

    @asynccontextmanager
    async def _state(self) -> AsyncIterator[tuple[AsyncConnection, datetime]]:
        async with self._pool.connection() as conn, conn.transaction():
            now = self._clock()
            await conn.execute(
                "insert into paper.account (collateral, marked_through, funding_through) "
                "values (%s, %s, %s) on conflict do nothing",
                (self._cfg.starting_collateral_usd, now, _floor_hour(now)),
            )
            account = await (await conn.execute("select * from paper.account for update")).fetchone()
            await self._advance(conn, account, now)
            yield conn, now

    async def _advance(self, conn: AsyncConnection, account: dict, now: datetime) -> None:
        hour = account["funding_through"] + HOUR
        marked = account["marked_through"]
        for mark in await marks_between(conn, self._source, marked, now):
            hour = await self._fund_until(conn, hour, mark.ts)
            await self._on_mark(conn, mark)
            marked = mark.ts
        hour = await self._fund_until(conn, hour, now)
        await conn.execute(
            "update paper.orders set status = 'expired', reason = 'order_expiry', updated_at = %s "
            "where status = any(%s) and expires_at <= %s",
            (now, list(LIVE), now),
        )
        await conn.execute(
            "update paper.account set marked_through = %s, funding_through = %s", (marked, hour - HOUR)
        )

    async def _fund_until(self, conn: AsyncConnection, hour: datetime, until: datetime) -> datetime:
        while hour <= until:
            for position in await self._open_positions(conn):
                mark = await latest_mark(conn, self._source, position.symbol, hour)
                rate = await funding_rate(conn, self._source, position.symbol, hour)
                if mark is None or rate is None:
                    continue
                moved, payment = engine.apply_funding(position, mark.px, rate)
                await self._save_position(conn, moved)
                await self._add_collateral(conn, -payment)
            hour += HOUR
        return hour

    async def _on_mark(self, conn: AsyncConnection, mark: Mark) -> None:
        if mark.symbol not in self._meta:
            return
        rows = await (
            await conn.execute(
                "select * from paper.orders where symbol = %s and status = any(%s) "
                "order by venue_order_index",
                (mark.symbol, list(LIVE)),
            )
        ).fetchall()
        for row in rows:
            if row["status"] == "pending" and engine.triggered(
                row["order_type"], row["side"], row["trigger_price"], mark.px
            ):
                await self._take(conn, row, mark.px, mark.ts)
            elif row["status"] == "open" and engine.limit_crossed(row["side"], row["price"], mark.px):
                await self._fill(conn, row, row["price"], "maker", mark.ts)
        await self._liquidate_if_crossed(conn, mark)

    async def _place(self, conn: AsyncConnection, payload: dict, now: datetime) -> str | None:
        coi = payload["client_order_index"]
        exists = await (
            await conn.execute("select 1 from paper.orders where client_order_index = %s", (coi,))
        ).fetchone()
        if exists:
            return "duplicate_client_order_index"
        meta = self._meta[payload["symbol"]]
        trigger = _unscale(payload["trigger_price"], meta.price_decimals)
        expiry = payload["order_expiry"]
        row = await (
            await conn.execute(
                "insert into paper.orders (client_order_index, symbol, side, order_type, tif, reduce_only, "
                "base, price, trigger_price, status, expires_at, created_at, updated_at) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning *",
                (
                    coi,
                    payload["symbol"],
                    payload["side"],
                    payload["order_type"],
                    payload["tif"],
                    payload["reduce_only"],
                    _unscale(payload["base_amount"], meta.size_decimals),
                    _unscale(payload["price"], meta.price_decimals),
                    trigger,
                    "open" if trigger is None else "pending",
                    datetime.fromisoformat(expiry) if expiry else None,
                    now,
                    now,
                ),
            )
        ).fetchone()
        if trigger is None:
            await self._match_new(conn, row, now)
        return None

    async def _match_new(self, conn: AsyncConnection, row: dict, now: datetime) -> None:
        mark = await latest_mark(conn, self._source, row["symbol"], now)
        if mark is not None and await self._take(conn, row, mark.px, now, on_miss=None):
            return
        if row["tif"] == "ioc" or row["order_type"] == "market":
            await self._close(conn, row, "cancelled", "ioc_unfilled", now)

    async def _take(
        self,
        conn: AsyncConnection,
        row: dict,
        mark: Decimal,
        ts: datetime,
        on_miss: str | None = "outside_limit_price",
    ) -> bool:
        touch = await latest_touch(conn, self._source, row["symbol"], ts)
        px = engine.taker_px(row["side"], touch, mark, self._cfg.slippage_bps) if touch else None
        if px is None or not engine.within_limit(row["side"], px, row["price"]):
            if on_miss:
                await self._close(conn, row, "cancelled", on_miss if touch else "no_book", ts)
            return False
        if row["tif"] == "post_only" and row["status"] == "open":
            await self._close(conn, row, "cancelled", "post_only_would_take", ts)
            return True
        await self._fill(conn, row, px, "taker", ts)
        return True

    async def _fill(
        self, conn: AsyncConnection, row: dict, px: Decimal, liquidity: str, ts: datetime
    ) -> None:
        wanted = row["base"] - row["filled_base"]
        position = await self._position(conn, row["symbol"])
        base = engine.reducible(position.base, row["side"], wanted) if row["reduce_only"] else wanted
        if base == 0:
            await self._close(conn, row, "cancelled", "reduce_only_no_position", ts)
            return
        await self._book_fill(conn, position, row["side"], base, px, liquidity, ts, row["client_order_index"])
        filled = row["filled_base"] + base
        avg = ((row["avg_fill_px"] or engine.ZERO) * row["filled_base"] + px * base) / filled
        status, reason = ("filled", None) if filled == row["base"] else ("cancelled", "reduce_only_clipped")
        await conn.execute(
            "update paper.orders set filled_base = %s, avg_fill_px = %s, status = %s, reason = %s, "
            "updated_at = %s where venue_order_index = %s",
            (filled, avg, status, reason, ts, row["venue_order_index"]),
        )

    async def _liquidate_if_crossed(self, conn: AsyncConnection, mark: Mark) -> None:
        position = await self._position(conn, mark.symbol)
        mmf = self._cfg.markets[mark.symbol].maintenance_margin_fraction
        liq = engine.liquidation_px(position, mmf)
        if liq is None or not engine.liquidated(position, liq, mark.px):
            return
        side = closing_side(position.base)
        await self._book_fill(conn, position, side, abs(position.base), liq, "liquidation", mark.ts, None)
        await conn.execute(
            "update paper.orders set status = 'cancelled', reason = 'liquidated', updated_at = %s "
            "where symbol = %s and reduce_only and status = any(%s)",
            (mark.ts, mark.symbol, list(LIVE)),
        )

    async def _book_fill(
        self,
        conn: AsyncConnection,
        position: engine.PaperPosition,
        side: Side,
        base: Decimal,
        px: Decimal,
        liquidity: str,
        ts: datetime,
        coi: int | None,
    ) -> None:
        effect = engine.apply_fill(position, side, base, px)
        bps = self._cfg.fee_bps.maker if liquidity == "maker" else self._cfg.fee_bps.taker
        paid = engine.fee(base, px, bps)
        await self._save_position(conn, effect.position)
        await self._add_collateral(conn, effect.realized - paid)
        await conn.execute(
            "insert into paper.fills (client_order_index, symbol, side, base, price, fee, liquidity, ts) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s)",
            (coi, position.symbol, side, base, px, paid, liquidity, ts),
        )

    async def _close(self, conn: AsyncConnection, row: dict, status: str, reason: str, ts: datetime) -> None:
        await conn.execute(
            "update paper.orders set status = %s, reason = %s, updated_at = %s where venue_order_index = %s",
            (status, reason, ts, row["venue_order_index"]),
        )

    async def _nonce(self, conn: AsyncConnection, api_key_index: int) -> int:
        await conn.execute(
            "insert into paper.nonces (api_key_index) values (%s) on conflict do nothing", (api_key_index,)
        )
        row = await (
            await conn.execute(
                "select next_nonce from paper.nonces where api_key_index = %s for update", (api_key_index,)
            )
        ).fetchone()
        return row["next_nonce"]

    async def _position(self, conn: AsyncConnection, symbol: str) -> engine.PaperPosition:
        row = await (
            await conn.execute(
                "select symbol, base, entry_px, margin, leverage, realized_pnl, funding_paid "
                "from paper.positions where symbol = %s",
                (symbol,),
            )
        ).fetchone()
        return engine.PaperPosition(**row) if row else engine.PaperPosition(symbol=symbol)

    async def _open_positions(self, conn: AsyncConnection) -> list[engine.PaperPosition]:
        rows = await (
            await conn.execute(
                "select symbol, base, entry_px, margin, leverage, realized_pnl, funding_paid "
                "from paper.positions where base <> 0 order by symbol"
            )
        ).fetchall()
        return [engine.PaperPosition(**r) for r in rows]

    async def _positions(self, conn: AsyncConnection) -> dict[str, VenuePosition]:
        result: dict[str, VenuePosition] = {}
        for p in await self._open_positions(conn):
            mark = await latest_mark(conn, self._source, p.symbol)
            mmf = self._cfg.markets[p.symbol].maintenance_margin_fraction
            result[p.symbol] = VenuePosition(
                symbol=p.symbol,
                base=p.base,
                entry_px=p.entry_px,
                mark=mark.px if mark else None,
                liq_px=engine.liquidation_px(p, mmf),
                upnl=engine.upnl(p, mark.px) if mark else engine.ZERO,
                funding_paid=p.funding_paid,
                margin=p.margin,
            )
        return result

    async def _save_position(self, conn: AsyncConnection, p: engine.PaperPosition) -> None:
        await conn.execute(
            "insert into paper.positions "
            "(symbol, base, entry_px, margin, leverage, realized_pnl, funding_paid) "
            "values (%s, %s, %s, %s, %s, %s, %s) on conflict (symbol) do update set base = excluded.base, "
            "entry_px = excluded.entry_px, margin = excluded.margin, leverage = excluded.leverage, "
            "realized_pnl = excluded.realized_pnl, funding_paid = excluded.funding_paid",
            (p.symbol, p.base, p.entry_px, p.margin, p.leverage, p.realized_pnl, p.funding_paid),
        )

    async def _add_collateral(self, conn: AsyncConnection, delta: Decimal) -> None:
        await conn.execute("update paper.account set collateral = collateral + %s", (delta,))
