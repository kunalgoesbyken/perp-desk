from datetime import date
from decimal import Decimal

import httpx
import psycopg
from lighter_fake import FIXTURES

from desk.data.oi_archive import sync_oi

TODAY = date(2026, 12, 1)
PARQUET = (FIXTURES / "oi" / "oi_2026-11-29.parquet").read_bytes()


def archive() -> tuple[httpx.AsyncClient, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if "date=2026-11-29" in request.url.path:
            return httpx.Response(200, content=PARQUET)
        status = 403 if "date=2026-11-30" in request.url.path else 404
        return httpx.Response(status, text="missing")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


async def stored(conn: psycopg.AsyncConnection) -> int:
    return (await (await conn.execute("select count(*) as n from market.oi_hourly")).fetchone())["n"]


async def test_present_days_load_and_missing_days_are_reported_not_raised(
    own_db: psycopg.AsyncConnection,
) -> None:
    client, seen = archive()
    result = await sync_oi(own_db, client, ["BTC", "ETH", "SOL"], 3, TODAY)
    assert result.loaded == {date(2026, 11, 29): 72}
    assert result.missing == {date(2026, 11, 28): "404", date(2026, 11, 30): "403"}
    assert len(seen) == 3
    assert await stored(own_db) == 72
    row = await (
        await own_db.execute(
            "select oi_base, oi_usd, mark from market.oi_hourly where symbol = 'BTC' "
            "and hour = '2026-11-29T00:00:00Z'"
        )
    ).fetchone()
    assert row == {
        "oi_base": Decimal("4261.46594"),
        "oi_usd": Decimal("252361456.087236"),
        "mark": Decimal("59219.4"),
    }


async def test_second_sync_keeps_counts_and_restores_a_changed_value(own_db: psycopg.AsyncConnection) -> None:
    client, _ = archive()
    await sync_oi(own_db, client, ["BTC", "ETH", "SOL"], 3, TODAY)
    await own_db.execute("update market.oi_hourly set oi_base = 1 where symbol = 'BTC'")
    await own_db.commit()
    await sync_oi(own_db, client, ["BTC", "ETH", "SOL"], 3, TODAY)
    assert await stored(own_db) == 72
    row = await (
        await own_db.execute("select count(*) as n from market.oi_hourly where oi_base = 1")
    ).fetchone()
    assert row["n"] == 0


async def test_symbols_outside_the_request_are_ignored(own_db: psycopg.AsyncConnection) -> None:
    client, _ = archive()
    result = await sync_oi(own_db, client, ["BTC"], 3, TODAY)
    assert result.loaded == {date(2026, 11, 29): 24}
    assert await stored(own_db) == 24


async def test_the_current_day_is_never_requested(own_db: psycopg.AsyncConnection) -> None:
    client, seen = archive()
    await sync_oi(own_db, client, ["BTC"], 1, TODAY)
    assert seen == ["/v1.1/lighter/core/mainnet/open_interest_hourly/date=2026-11-30/oi.parquet"]
