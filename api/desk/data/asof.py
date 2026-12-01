from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict


class Row(BaseModel):
    model_config = ConfigDict(frozen=True)

    ref: str


class Candle(Row):
    symbol: str
    interval: str
    open_time: datetime
    close_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_base: Decimal
    volume_quote: Decimal | None


class Funding(Row):
    symbol: str
    time: datetime
    rate_per_hour: Decimal


class OiHour(Row):
    symbol: str
    hour: datetime
    oi_base: Decimal
    oi_usd: Decimal
    mark: Decimal


class MarketCtx(Row):
    symbol: str
    ts: datetime
    mark: Decimal
    index_price: Decimal | None
    funding_rate: Decimal | None
    oi_usd: Decimal | None
    oi_base: Decimal | None
    recv_ts: datetime


class BookTop(Row):
    symbol: str
    ts: datetime
    best_bid: Decimal
    best_ask: Decimal
    bids: tuple[tuple[str, str], ...]
    asks: tuple[tuple[str, str], ...]


class NewsItem(Row):
    id: int
    source: str
    url: str
    title: str
    summary: str | None
    published_at: datetime | None
    fetched_at: datetime
    seen_at: datetime


class Sentiment(Row):
    source: str
    ts: datetime
    value: Decimal
    label: str | None


@dataclass(frozen=True)
class Spec:
    model: type[Row]
    table: str
    ref: Callable[[dict], str]
    key: Callable[[dict], dict]
    data_ts: Callable[[dict], datetime]


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


CANDLE = Spec(
    Candle,
    "market.candles",
    lambda r: f"candles:{r['symbol']}:{r['interval']}:{iso(r['open_time'])}",
    lambda r: {"symbol": r["symbol"], "interval": r["interval"], "open_time": iso(r["open_time"])},
    lambda r: r["close_time"],
)
FUNDING = Spec(
    Funding,
    "market.funding",
    lambda r: f"funding:{r['symbol']}:{iso(r['time'])}",
    lambda r: {"symbol": r["symbol"], "time": iso(r["time"])},
    lambda r: r["time"],
)
OI = Spec(
    OiHour,
    "market.oi_hourly",
    lambda r: f"oi_hourly:{r['symbol']}:{iso(r['hour'])}",
    lambda r: {"symbol": r["symbol"], "hour": iso(r["hour"])},
    lambda r: r["hour"],
)
CTX = Spec(
    MarketCtx,
    "market.market_ctx",
    lambda r: f"market_ctx:{r['symbol']}:{iso(r['ts'])}",
    lambda r: {"symbol": r["symbol"], "ts": iso(r["ts"])},
    lambda r: r["ts"],
)
BOOK = Spec(
    BookTop,
    "market.book_top",
    lambda r: f"book_top:{r['symbol']}:{iso(r['ts'])}",
    lambda r: {"symbol": r["symbol"], "ts": iso(r["ts"])},
    lambda r: r["ts"],
)
NEWS = Spec(
    NewsItem,
    "market.news",
    lambda r: f"news:{r['id']}",
    lambda r: {"id": r["id"]},
    lambda r: r["seen_at"],
)
SENTIMENT = Spec(
    Sentiment,
    "market.sentiment",
    lambda r: f"sentiment:{r['source']}:{iso(r['ts'])}",
    lambda r: {"source": r["source"], "ts": iso(r["ts"])},
    lambda r: r["ts"],
)


class DataView:
    def __init__(
        self,
        conn: AsyncConnection,
        as_of: datetime,
        run_id: str | None = None,
        source_network: str = "mainnet",
    ) -> None:
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        self._conn = conn
        self.as_of = as_of
        self._run_id = run_id
        self._network = source_network

    async def _read(self, spec: Spec, query: str, args: dict[str, Any]) -> list[Any]:
        args = {"as_of": self.as_of, "network": self._network, **args}
        rows = await (await self._conn.execute(query, args)).fetchall()
        models = [
            spec.model(ref=spec.ref(r), **{k: v for k, v in r.items() if k in spec.model.model_fields})
            for r in rows
        ]
        await self._log(spec, rows, models)
        return models

    async def _log(self, spec: Spec, rows: list[dict], models: list[Row]) -> None:
        if not self._run_id or not rows:
            return
        async with self._conn.cursor() as cur:
            await cur.executemany(
                "insert into desk.run_reads (run_id, ref, table_name, row_key, data_ts) "
                "values (%s, %s, %s, %s, %s)",
                [
                    (self._run_id, m.ref, spec.table, Jsonb(spec.key(r)), spec.data_ts(r))
                    for r, m in zip(rows, models, strict=True)
                ],
            )

    async def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]:
        return await self._read(
            CANDLE,
            "select * from (select * from market.candles "
            "where source_network = %(network)s and symbol = %(symbol)s and interval = %(interval)s "
            "and close_time <= %(as_of)s order by open_time desc limit %(limit)s) t order by open_time",
            {"symbol": symbol, "interval": interval, "limit": limit},
        )

    async def funding(self, symbol: str, since: datetime) -> list[Funding]:
        return await self._read(
            FUNDING,
            "select * from market.funding where source_network = %(network)s and symbol = %(symbol)s "
            "and time <= %(as_of)s and time >= %(since)s order by time",
            {"symbol": symbol, "since": since},
        )

    async def oi_hourly(self, symbol: str, since: datetime) -> list[OiHour]:
        return await self._read(
            OI,
            "select * from market.oi_hourly where source_network = %(network)s and symbol = %(symbol)s "
            "and hour <= %(as_of)s and hour >= %(since)s order by hour",
            {"symbol": symbol, "since": since},
        )

    async def market_ctx_latest(self, symbol: str) -> MarketCtx | None:
        rows = await self._read(
            CTX,
            "select * from market.market_ctx where source_network = %(network)s and symbol = %(symbol)s "
            "and ts <= %(as_of)s order by ts desc limit 1",
            {"symbol": symbol},
        )
        return rows[0] if rows else None

    async def book_top_latest(self, symbol: str) -> BookTop | None:
        rows = await self._read(
            BOOK,
            "select * from market.book_top where source_network = %(network)s and symbol = %(symbol)s "
            "and ts <= %(as_of)s order by ts desc limit 1",
            {"symbol": symbol},
        )
        return rows[0] if rows else None

    async def news(self, limit: int, since: datetime | None = None) -> list[NewsItem]:
        return await self._read(
            NEWS,
            "select *, greatest(published_at, fetched_at) as seen_at from market.news "
            "where greatest(published_at, fetched_at) <= %(as_of)s "
            "and (%(since)s::timestamptz is null or greatest(published_at, fetched_at) >= %(since)s) "
            "order by greatest(published_at, fetched_at) desc, id desc limit %(limit)s",
            {"since": since, "limit": limit},
        )

    async def sentiment_latest(self) -> list[Sentiment]:
        return await self._read(
            SENTIMENT,
            "select distinct on (source) * from market.sentiment "
            "where ts <= %(as_of)s order by source, ts desc",
            {},
        )
