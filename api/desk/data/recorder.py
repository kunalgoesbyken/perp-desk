import asyncio
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import structlog
import websockets
from psycopg.types.json import Jsonb

from desk import config
from desk.data.backfill import heal_since_last
from desk.data.lighter_rest import LighterError, LighterRest, percent_to_fraction
from desk.data.lighter_ws import STATS_CHANNEL, Connect, LighterWS
from desk.data.news import run_news_poller
from desk.data.quality import FeedStatus

log = structlog.get_logger()
RECOVERABLE = (httpx.HTTPError, ValueError, LighterError, psycopg.Error)

BOOK_CHANNEL = "book_top"
CANDLES_CHANNEL = "candles_1m"


def ctx_row(stats: dict[str, Any]) -> dict[str, Decimal | None] | None:
    mark = Decimal(stats["mark_price"]) if stats.get("mark_price") else Decimal(0)
    if mark <= 0:
        return None
    oi_usd = Decimal(stats["open_interest_usd"]) if stats.get("open_interest_usd") else None
    funding = stats.get("current_funding_rate")
    index = stats.get("index_price")
    return {
        "mark": mark,
        "index_price": Decimal(index) if index else None,
        "funding_rate": percent_to_fraction(Decimal(funding)) if funding is not None else None,
        "oi_usd": oi_usd,
        "oi_base": oi_usd / mark if oi_usd is not None else None,
    }


class ContextWriter:
    def __init__(self, pool: Any, source_network: str, every_s: float) -> None:
        self._pool = pool
        self._network = source_network
        self._every = timedelta(seconds=every_s)
        self._last: dict[str, datetime] = {}

    async def __call__(
        self, symbol: str, stats: dict[str, Any], server_ts: datetime, recv_ts: datetime
    ) -> None:
        previous = self._last.get(symbol)
        if previous is not None and recv_ts - previous < self._every:
            return
        row = ctx_row(stats)
        if row is None:
            log.warning("recorder.ctx_skipped", symbol=symbol, reason="no mark price")
            return
        self._last[symbol] = recv_ts
        async with self._pool.connection() as conn:
            await conn.execute(
                "insert into market.market_ctx (source_network, symbol, ts, mark, index_price, "
                "funding_rate, oi_usd, oi_base, recv_ts) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict do nothing",
                (
                    self._network,
                    symbol,
                    min(server_ts, recv_ts),
                    row["mark"],
                    row["index_price"],
                    row["funding_rate"],
                    row["oi_usd"],
                    row["oi_base"],
                    recv_ts,
                ),
            )
            await conn.commit()


async def record_book_top(
    pool: Any, rest: LighterRest, source_network: str, symbols: Sequence[str], status: FeedStatus
) -> int:
    cfg = config.desk()["recorder"]
    stored = 0
    for symbol in symbols:
        try:
            top = await rest.book_top(symbol, cfg["book_levels"], cfg["book_orders_fetch"])
        except RECOVERABLE as exc:
            log.warning("recorder.book_failed", symbol=symbol, error=type(exc).__name__)
            await status.error(BOOK_CHANNEL, symbol, f"{type(exc).__name__}: {exc}")
            continue
        async with pool.connection() as conn:
            await conn.execute(
                "insert into market.book_top (source_network, symbol, ts, best_bid, best_ask, bids, asks) "
                "values (%s, %s, %s, %s, %s, %s, %s) on conflict do nothing",
                (
                    source_network,
                    symbol,
                    top.ts,
                    top.best_bid,
                    top.best_ask,
                    Jsonb(top.bids),
                    Jsonb(top.asks),
                ),
            )
            await conn.commit()
        await status.seen(BOOK_CHANNEL, symbol)
        stored += 1
    return stored


async def refresh_candles(
    pool: Any,
    rest: LighterRest,
    source_network: str,
    symbols: Sequence[str],
    now: datetime | None = None,
) -> dict[str, int]:
    cfg = config.desk()
    intervals = [*cfg["backfill"]["intervals"], *cfg["backfill"]["recorder_intervals"]]
    lookback = timedelta(seconds=cfg["recorder"]["candles_1m_every_s"] * 2)
    async with pool.connection() as conn:
        return await heal_since_last(
            conn, rest, symbols, intervals, now, source_network=source_network, seed_lookback=lookback
        )


class Recorder:
    def __init__(
        self,
        pool: Any,
        rests: dict[str, LighterRest],
        symbols: Sequence[str],
        *,
        http: httpx.AsyncClient,
        connect: Connect = websockets.connect,
    ) -> None:
        self._pool = pool
        self._rests = rests
        self._symbols = list(symbols)
        self._http = http
        self._connect = connect
        self._cfg = config.desk()["recorder"]
        self._reference = config.networks().reference_network

    def _status(self, network: str) -> FeedStatus:
        return FeedStatus(self._pool, network, self._cfg["feed_status_every_s"])

    async def heal(self) -> None:
        if self._reference not in self._rests:
            return
        await refresh_candles(self._pool, self._rests[self._reference], self._reference, self._symbols)

    async def _market_ids(self, network: str) -> dict[int, str]:
        details = await self._rests[network].market_details()
        return {details[s].market_id: s for s in self._symbols}

    async def _ws(self, network: str) -> None:
        backoff = self._cfg["reconnect_backoff_s"]
        ws = LighterWS(
            url=config.networks().venues[network].ws_url,
            markets=await self._market_ids(network),
            on_stats=ContextWriter(self._pool, network, self._cfg["market_ctx_every_s"]),
            status=self._status(network),
            ping_s=self._cfg["ws_ping_s"],
            backoff_min_s=backoff["min"],
            backoff_max_s=backoff["max"],
            on_reconnect=self.heal if network == self._reference else None,
            connect=self._connect,
        )
        await ws.run()

    async def _every(self, seconds: float, action) -> None:
        while True:
            try:
                await action()
            except RECOVERABLE as exc:
                log.warning("recorder.loop_failed", action=action.__name__, error=type(exc).__name__)
            await asyncio.sleep(seconds)

    async def run(self) -> None:
        reference_status = self._status(self._reference)
        await reference_status.register(
            [(STATS_CHANNEL, s) for s in self._symbols]
            + [(BOOK_CHANNEL, s) for s in self._symbols]
            + [(CANDLES_CHANNEL, "")]
        )
        await self.heal()
        rest = self._rests[self._reference]

        async def book() -> None:
            await record_book_top(self._pool, rest, self._reference, self._symbols, reference_status)

        async def candles() -> None:
            await self.heal()
            await reference_status.seen(CANDLES_CHANNEL)

        async with asyncio.TaskGroup() as group:
            for network in self._rests:
                group.create_task(self._ws(network))
            group.create_task(self._every(self._cfg["book_top_every_s"], book))
            group.create_task(self._every(self._cfg["candles_1m_every_s"], candles))
            group.create_task(run_news_poller(self._pool, self._http, reference_status))
