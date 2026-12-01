from datetime import timedelta
from decimal import Decimal

import pytest
from lighter_fake import FakeLighter, fixture, utc

from desk.data.lighter_rest import LighterError

NOW = utc(2026, 12, 1, 12)


def fake_with(path: str, name: str) -> FakeLighter:
    fake = FakeLighter(now=NOW)
    fake.body_by_path[path] = fixture(name)
    return fake


async def test_market_ids_resolve_by_symbol_among_perps_only() -> None:
    rest = FakeLighter(now=NOW).rest()
    assert [await rest.market_id(s) for s in ("ETH", "BTC", "SOL")] == [0, 1, 2]
    with pytest.raises(LighterError):
        await rest.market_id("LINK/USDC")
    with pytest.raises(LighterError):
        await rest.market_id("DOGE")


async def test_market_details_carry_mark_and_two_sided_open_interest() -> None:
    details = await FakeLighter(now=NOW).rest().market_details()
    assert sorted(details) == ["BTC", "ETH", "SOL"]
    btc = details["BTC"]
    assert btc.market_id == 1
    assert btc.oi_usd == Decimal("251811520.451776")
    assert btc.mark == Decimal("61218.4")


async def test_candles_get_a_close_time_and_exact_decimals() -> None:
    fake = fake_with("/api/v1/candles", "lighter/candles_15m.json")
    start = utc(2026, 12, 1, 8)
    rows = await fake.rest().candles("BTC", "15m", start, start + timedelta(hours=4))
    assert len(rows) == 16
    assert rows[0].close_time - rows[0].open_time == timedelta(minutes=15)
    assert rows[0].open_time.timestamp() * 1000 == 1796114700000
    assert rows[0].open == Decimal("60800.9")
    assert isinstance(rows[0].volume_base, Decimal)
    assert [r.open_time for r in rows] == sorted(r.open_time for r in rows)
    path, params = fake.calls[-1]
    assert params["market_id"] == "1"
    assert params["resolution"] == "15m"
    assert params["count_back"] == "0"
    assert params["start_timestamp"] == str(round(start.timestamp() * 1000))
    assert params["end_timestamp"] == str(round((start + timedelta(hours=4)).timestamp() * 1000) + 1000)


async def test_funding_request_uses_seconds_not_milliseconds() -> None:
    fake = fake_with("/api/v1/fundings", "lighter/fundings_1h.json")
    await fake.rest().fundings("BTC", "1h", utc(2026, 12, 1, 6), NOW)
    _, params = fake.calls[-1]
    assert params["start_timestamp"] == str(int(utc(2026, 12, 1, 5).timestamp()))
    assert params["end_timestamp"] == str(int(NOW.timestamp()) + 1)


async def test_book_top_aggregates_orders_into_sorted_levels() -> None:
    top = await FakeLighter(now=NOW).rest().book_top("BTC", 10, 50)
    assert len(top.bids) <= 10 and len(top.asks) <= 10
    bid_prices = [Decimal(p) for p, _ in top.bids]
    ask_prices = [Decimal(p) for p, _ in top.asks]
    assert bid_prices == sorted(bid_prices, reverse=True)
    assert ask_prices == sorted(ask_prices)
    assert top.best_bid == bid_prices[0] < top.best_ask == ask_prices[0]
