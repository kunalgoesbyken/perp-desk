import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from psycopg import AsyncConnection

from desk.data.lighter_rest import LighterRest, interval_delta
from desk.data.ratelimit import RateLimiter

FIXTURES = Path(__file__).parent / "fixtures"
PAGE = 500


def fixture(name: str) -> dict | list:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Killed(Exception):
    pass


class FakeLighter:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.calls: list[tuple[str, dict]] = []
        self.kill_after_candle_calls: int | None = None
        self.hidden_once: set[tuple[str, int]] = set()
        self.hidden: set[tuple[str, int]] = set()
        details = fixture("lighter/order_book_details.json")
        self.symbol_by_id = {
            m["market_id"]: m["symbol"] for m in details["order_book_details"] if m["market_type"] == "perp"
        }
        self.body_by_path: dict[str, dict] = {
            "/api/v1/orderBookDetails": details,
            "/api/v1/orderBookOrders": fixture("lighter/order_book_orders.json"),
        }

    def candle_calls(self) -> int:
        return sum(1 for path, _ in self.calls if path == "/api/v1/candles")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._handle), base_url="https://fake.lighter")

    def rest(self) -> LighterRest:
        limiter = RateLimiter(10_000, 0)
        return LighterRest("https://fake.lighter", limiter, timeout_s=5, max_attempts=2, client=self.client())

    def _handle(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        path = request.url.path
        self.calls.append((path, params))
        if path in self.body_by_path:
            return httpx.Response(200, json=self.body_by_path[path])
        if path == "/api/v1/candles":
            if (
                self.kill_after_candle_calls is not None
                and self.candle_calls() > self.kill_after_candle_calls
            ):
                raise Killed("killed mid backfill")
            return self._windowed(params, 1000, self._candles)
        if path == "/api/v1/fundings":
            return self._windowed(params, 1, self._fundings)
        raise AssertionError(f"unexpected request {path}")

    def _windowed(self, params: dict, min_span: int, build) -> httpx.Response:
        if int(params["end_timestamp"]) - int(params["start_timestamp"]) < min_span:
            return httpx.Response(400, json={"code": 22400, "message": "end_timestamp must be greater"})
        return httpx.Response(200, json=build(params))

    def _candles(self, params: dict) -> dict:
        step = int(interval_delta(params["resolution"]).total_seconds() * 1000)
        symbol = self.symbol_by_id[int(params["market_id"])]
        start, end = int(params["start_timestamp"]), int(params["end_timestamp"])
        now_ms = int(self.now.timestamp() * 1000)
        first = -(-start // step) * step
        slots = [t for t in range(first, min(end - 1, now_ms) + 1, step)]
        rows = []
        for t in slots:
            key = (params["resolution"], t)
            if key in self.hidden_once:
                self.hidden_once.discard(key)
                continue
            if key in self.hidden:
                continue
            base = 60000 + (t // step) % 997
            rows.append(
                {
                    "t": t,
                    "o": base,
                    "h": base + 5.5,
                    "l": base - 5.5,
                    "c": base + 1.25,
                    "v": 10.5,
                    "V": 630000.5,
                    "i": t,
                }
            )
        return {"code": 200, "r": params["resolution"], "c": rows[-PAGE:], "symbol": symbol}

    def _fundings(self, params: dict) -> dict:
        start, end = int(params["start_timestamp"]), int(params["end_timestamp"])
        now_s = int(self.now.timestamp())
        first = (start // 3600 + 1) * 3600
        rows = []
        for t in range(first, min(end - 1, now_s) + 1, 3600):
            hour = t // 3600
            rows.append(
                {
                    "timestamp": t,
                    "value": "0.1",
                    "rate": f"{(hour % 7) / 1000:.4f}",
                    "direction": "short" if hour % 2 else "long",
                }
            )
        return {"code": 200, "resolution": "1h", "fundings": rows[-750:]}


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def hours(n: int) -> timedelta:
    return timedelta(hours=n)


async def series_counts(conn: AsyncConnection) -> dict[str, int]:
    rows = await (
        await conn.execute(
            "select 'candles_' || interval || ':' || symbol as k, count(*) as n from market.candles "
            "group by 1 union all select 'funding:' || symbol, count(*) from market.funding group by 1"
        )
    ).fetchall()
    return {r["k"]: r["n"] for r in rows}
