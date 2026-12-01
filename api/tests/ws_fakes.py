import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from lighter_fake import fixture
from websockets.exceptions import ConnectionClosedError

from desk.data.lighter_ws import LighterWS
from desk.data.quality import FeedStatus
from desk.db import pool

MARKETS = {0: "ETH", 1: "BTC", 2: "SOL"}


def stats_message(market_id: int = 1, mark: str = "61222.2", server_ms: int = 1796129006743) -> str:
    message = fixture("lighter/ws_market_stats.json")[1]
    message["market_stats"]["market_id"] = market_id
    message["market_stats"]["symbol"] = MARKETS.get(market_id, "XXX")
    message["market_stats"]["mark_price"] = mark
    message["timestamp"] = server_ms
    return json.dumps(message)


def dropped() -> ConnectionClosedError:
    return ConnectionClosedError(None, None)


class FakeSocket:
    def __init__(self, script: list[str | Exception]) -> None:
        self.script = list(script)
        self.sent: list[str] = []

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def recv(self) -> str:
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            await asyncio.sleep(0)
            return item
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class FakeConnect:
    def __init__(self, sockets: list[FakeSocket]) -> None:
        self.sockets = sockets
        self.opened = 0

    def __call__(self, url: str):
        @asynccontextmanager
        async def session():
            socket = self.sockets[self.opened]
            self.opened += 1
            yield socket

        return session()


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class CountingPool:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.writes = 0

    def connection(self):
        self.writes += 1
        return self.inner.connection()


async def open_pool(dsn: str):
    p = pool(dsn)
    await p.open()
    return p


async def instant_sleep(_: float) -> None:
    await asyncio.sleep(0.005)


def make_ws(
    connect, status: FeedStatus, on_stats, on_reconnect=None, sleep=instant_sleep, jitter=None
) -> LighterWS:
    kwargs = {"jitter": jitter} if jitter else {}
    return LighterWS(
        url="wss://fake/stream",
        markets=MARKETS,
        on_stats=on_stats,
        status=status,
        ping_s=50,
        backoff_min_s=1,
        backoff_max_s=60,
        on_reconnect=on_reconnect,
        connect=connect,
        sleep=sleep,
        **kwargs,
    )
