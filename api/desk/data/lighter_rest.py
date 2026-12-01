import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import structlog

from desk import config
from desk.data.ratelimit import RateLimiter

log = structlog.get_logger()

THROTTLED = frozenset({405, 429})
PERCENT = Decimal(100)
UNIT_SECONDS = {"m": 60, "h": 3600}
SHORT, LONG = "short", "long"
END_PAD_MS = 1000


class LighterError(Exception):
    pass


def interval_delta(interval: str) -> timedelta:
    return timedelta(seconds=int(interval[:-1]) * UNIT_SECONDS[interval[-1]])


def percent_to_fraction(value: Decimal) -> Decimal:
    return value / PERCENT


def normalise_funding(rate: str | Decimal, direction: str) -> Decimal:
    if direction not in (LONG, SHORT):
        raise LighterError(f"unknown funding direction {direction!r}")
    fraction = percent_to_fraction(Decimal(rate))
    return -fraction if direction == SHORT else fraction


def _ms(value: datetime) -> int:
    return round(value.timestamp() * 1000)


def _from_ms(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1000, UTC)


@dataclass(frozen=True, slots=True)
class CandleRow:
    symbol: str
    interval: str
    open_time: datetime
    close_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_base: Decimal
    volume_quote: Decimal

    @property
    def key_time(self) -> datetime:
        return self.open_time

    @property
    def available_at(self) -> datetime:
        return self.close_time


@dataclass(frozen=True, slots=True)
class FundingRow:
    symbol: str
    time: datetime
    rate_per_hour: Decimal

    @property
    def key_time(self) -> datetime:
        return self.time

    @property
    def available_at(self) -> datetime:
        return self.time


@dataclass(frozen=True, slots=True)
class BookTop:
    symbol: str
    ts: datetime
    best_bid: Decimal
    best_ask: Decimal
    bids: list[list[str]]
    asks: list[list[str]]


@dataclass(frozen=True, slots=True)
class MarketDetails:
    symbol: str
    market_id: int
    mark: Decimal
    index_price: Decimal
    oi_usd: Decimal


def _levels(orders: list[dict], levels: int, *, descending: bool) -> list[list[str]]:
    by_price: dict[Decimal, Decimal] = {}
    for order in orders:
        price = Decimal(order["price"])
        by_price[price] = by_price.get(price, Decimal(0)) + Decimal(order["remaining_base_amount"])
    ranked = sorted(by_price.items(), reverse=descending)[:levels]
    return [[str(price), str(size)] for price, size in ranked]


def build_rest(source_network: str, *, client: httpx.AsyncClient | None = None) -> "LighterRest":
    networks = config.networks()
    http = config.desk()["http"]
    limiter = RateLimiter(networks.rest.requests_per_min, networks.rest.cooldown_s)
    return LighterRest(
        networks.venues[source_network].rest_url,
        limiter,
        timeout_s=http["timeout_s"],
        max_attempts=http["max_attempts"],
        client=client,
    )


class LighterRest:
    def __init__(
        self,
        base_url: str,
        limiter: RateLimiter,
        *,
        timeout_s: float,
        max_attempts: int,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._limiter = limiter
        self._max_attempts = max_attempts
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=timeout_s)
        self._ids: dict[str, int] | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None, *, priority: bool = False) -> dict:
        for attempt in range(1, self._max_attempts + 1):
            last = attempt == self._max_attempts
            await self._limiter.acquire(priority=priority)
            started = time.perf_counter()
            try:
                resp = await self._client.get(path, params=params)
            except httpx.TransportError as exc:
                log.warning("lighter.rest", endpoint=path, error=type(exc).__name__, attempt=attempt)
                if last:
                    raise
                continue
            log.info(
                "lighter.rest",
                endpoint=path,
                status=resp.status_code,
                ms=round((time.perf_counter() - started) * 1000),
            )
            if resp.status_code in THROTTLED:
                self._limiter.cooldown()
            if (resp.status_code in THROTTLED or resp.status_code >= 500) and not last:
                continue
            resp.raise_for_status()
            body = json.loads(resp.content, parse_float=Decimal)
            if body.get("code", 200) != 200:
                raise LighterError(f"{path}: {body}")
            return body
        raise AssertionError("unreachable")

    async def market_details(self, *, priority: bool = False) -> dict[str, MarketDetails]:
        body = await self._get("/api/v1/orderBookDetails", priority=priority)
        details = {
            m["symbol"]: MarketDetails(
                symbol=m["symbol"],
                market_id=m["market_id"],
                mark=Decimal(m["mark_price"]),
                index_price=Decimal(m["index_price"]),
                oi_usd=Decimal(m["open_interest_usd"]),
            )
            for m in body["order_book_details"]
            if m["market_type"] == "perp"
        }
        self._ids = {symbol: d.market_id for symbol, d in details.items()}
        return details

    async def market_id(self, symbol: str) -> int:
        if self._ids is None:
            await self.market_details()
        assert self._ids is not None
        if symbol not in self._ids:
            raise LighterError(f"no perp market named {symbol}")
        return self._ids[symbol]

    async def candles(
        self, symbol: str, interval: str, start: datetime, end: datetime, *, priority: bool = False
    ) -> list[CandleRow]:
        params = {
            "market_id": await self.market_id(symbol),
            "resolution": interval,
            "start_timestamp": _ms(start),
            "end_timestamp": _ms(end) + END_PAD_MS,
            "count_back": 0,
        }
        body = await self._get("/api/v1/candles", params, priority=priority)
        step = interval_delta(interval)
        return [
            CandleRow(
                symbol=symbol,
                interval=interval,
                open_time=(opened := _from_ms(c["t"])),
                close_time=opened + step,
                open=Decimal(c["o"]),
                high=Decimal(c["h"]),
                low=Decimal(c["l"]),
                close=Decimal(c["c"]),
                volume_base=Decimal(c["v"]),
                volume_quote=Decimal(c["V"]),
            )
            for c in sorted(body["c"], key=lambda c: c["t"])
        ]

    async def fundings(
        self, symbol: str, interval: str, start: datetime, end: datetime, *, priority: bool = False
    ) -> list[FundingRow]:
        params = {
            "market_id": await self.market_id(symbol),
            "resolution": interval,
            "start_timestamp": int(start.timestamp()) - int(interval_delta(interval).total_seconds()),
            "end_timestamp": int(end.timestamp()) + END_PAD_MS // 1000,
            "count_back": 0,
        }
        body = await self._get("/api/v1/fundings", params, priority=priority)
        return [
            FundingRow(
                symbol=symbol,
                time=datetime.fromtimestamp(f["timestamp"], UTC),
                rate_per_hour=normalise_funding(f["rate"], f["direction"]),
            )
            for f in sorted(body["fundings"], key=lambda f: f["timestamp"])
        ]

    async def book_top(
        self, symbol: str, levels: int, fetch_orders: int, *, priority: bool = False
    ) -> BookTop:
        params = {"market_id": await self.market_id(symbol), "limit": fetch_orders}
        body = await self._get("/api/v1/orderBookOrders", params, priority=priority)
        bids = _levels(body["bids"], levels, descending=True)
        asks = _levels(body["asks"], levels, descending=False)
        if not bids or not asks:
            raise LighterError(f"{symbol}: empty book side")
        return BookTop(
            symbol=symbol,
            ts=datetime.now(UTC),
            best_bid=Decimal(bids[0][0]),
            best_ask=Decimal(asks[0][0]),
            bids=bids,
            asks=asks,
        )
