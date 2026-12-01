import asyncio
import json
import random
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any, Protocol

import structlog
import websockets
from websockets.exceptions import ConnectionClosed

from desk.data.lighter_rest import from_ms
from desk.data.quality import FeedStatus

log = structlog.get_logger()

STATS_CHANNEL = "market_stats"
STATS_TYPES = frozenset({"subscribed/market_stats", "update/market_stats"})
PING = json.dumps({"type": "ping"})

OnStats = Callable[[str, dict[str, Any], datetime, datetime], Awaitable[None]]
OnReconnect = Callable[[], Awaitable[None]]


class Transport(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str: ...


Connect = Callable[[str], AbstractAsyncContextManager[Transport]]


class LighterWS:
    def __init__(
        self,
        *,
        url: str,
        markets: dict[int, str],
        on_stats: OnStats,
        status: FeedStatus,
        ping_s: float,
        backoff_min_s: float,
        backoff_max_s: float,
        on_reconnect: OnReconnect | None = None,
        connect: Connect = websockets.connect,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._url = url
        self._markets = markets
        self._on_stats = on_stats
        self._status = status
        self._ping_s = ping_s
        self._backoff = (backoff_min_s, backoff_max_s)
        self._on_reconnect = on_reconnect
        self._connect = connect
        self._sleep = sleep
        self._jitter = jitter
        self._stopped = False
        self._connected_once = False
        self._tasks: set[asyncio.Task] = set()

    def stop(self) -> None:
        self._stopped = True

    def backoff_delay(self, attempt: int) -> float:
        low, high = self._backoff
        return self._jitter(low, min(high, low * 2**attempt))

    async def run(self) -> None:
        attempt = 0
        try:
            while not self._stopped:
                try:
                    async with self._connect(self._url) as ws:
                        await self._subscribe(ws)
                        attempt = 0
                        self._after_connect()
                        await self._read(ws)
                except (ConnectionClosed, OSError, TimeoutError) as exc:
                    log.warning("ws.disconnected", url=self._url, error=type(exc).__name__)
                    await self._status.error(STATS_CHANNEL, "", f"{type(exc).__name__}: {exc}")
                if self._stopped:
                    break
                await self._sleep(self.backoff_delay(attempt))
                attempt += 1
        finally:
            for task in self._tasks:
                task.cancel()

    def _after_connect(self) -> None:
        reconnecting, self._connected_once = self._connected_once, True
        if reconnecting and self._on_reconnect is not None:
            task = asyncio.create_task(self._reconnect_hook())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _reconnect_hook(self) -> None:
        try:
            await self._on_reconnect()
        except Exception:
            log.exception("ws.reconnect_hook_failed")

    async def _subscribe(self, ws: Transport) -> None:
        for market_id in self._markets:
            await ws.send(json.dumps({"type": "subscribe", "channel": f"{STATS_CHANNEL}/{market_id}"}))

    async def _read(self, ws: Transport) -> None:
        pinger = asyncio.create_task(self._ping(ws))
        try:
            while True:
                await self._handle(await asyncio.wait_for(ws.recv(), timeout=self._ping_s * 3))
        finally:
            pinger.cancel()

    async def _ping(self, ws: Transport) -> None:
        while True:
            await self._sleep(self._ping_s)
            await ws.send(PING)

    async def _handle(self, raw: str) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            log.warning("ws.bad_message")
            return
        if message.get("type") not in STATS_TYPES:
            return
        stats = message.get("market_stats")
        if not isinstance(stats, dict):
            log.warning("ws.bad_message")
            return
        symbol = self._markets.get(stats.get("market_id"))
        if symbol is None:
            return
        await self._status.seen(STATS_CHANNEL, symbol)
        recv_ts = datetime.now(UTC)
        server_ts = from_ms(message["timestamp"]) if "timestamp" in message else recv_ts
        try:
            await self._on_stats(symbol, stats, server_ts, recv_ts)
        except Exception:
            log.exception("ws.stats_handler_failed", symbol=symbol)
