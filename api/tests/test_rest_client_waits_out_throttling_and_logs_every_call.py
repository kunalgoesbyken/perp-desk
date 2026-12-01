import asyncio

import httpx
import pytest
import structlog
from lighter_fake import fixture

from desk.data.lighter_rest import LighterRest
from desk.data.ratelimit import RateLimiter


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept = 0.0

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds
        await asyncio.sleep(0)


def client_returning(statuses: list[int]) -> tuple[httpx.AsyncClient, list[int]]:
    seen: list[int] = []
    body = fixture("lighter/order_book_details.json")

    def handler(request: httpx.Request) -> httpx.Response:
        status = statuses[len(seen)] if len(seen) < len(statuses) else 200
        seen.append(status)
        return httpx.Response(status, json=body if status == 200 else {"message": "slow down"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://fake"), seen


def rest_on(clock: Clock, client: httpx.AsyncClient, attempts: int = 3) -> LighterRest:
    limiter = RateLimiter(45, 60.0, clock=clock.time, sleep=clock.sleep)
    return LighterRest("https://fake", limiter, timeout_s=5, max_attempts=attempts, client=client)


@pytest.mark.parametrize("status", [429, 405])
async def test_throttled_response_waits_the_cooldown_then_retries(status: int) -> None:
    clock = Clock()
    client, seen = client_returning([status])
    details = await rest_on(clock, client).market_details()
    assert seen == [status, 200]
    assert clock.slept >= 60.0
    assert "BTC" in details


async def test_server_errors_are_retried_without_a_cooldown() -> None:
    clock = Clock()
    client, seen = client_returning([503, 200])
    await rest_on(clock, client).market_details()
    assert seen == [503, 200]
    assert clock.slept == 0


async def test_gives_up_after_max_attempts() -> None:
    clock = Clock()
    client, seen = client_returning([429, 429])
    with pytest.raises(httpx.HTTPStatusError):
        await rest_on(clock, client, attempts=2).market_details()
    assert len(seen) == 2


async def test_client_errors_are_not_retried() -> None:
    clock = Clock()
    client, seen = client_returning([400])
    with pytest.raises(httpx.HTTPStatusError):
        await rest_on(clock, client).market_details()
    assert seen == [400]


async def test_every_call_is_logged_with_endpoint_status_and_ms() -> None:
    client, _ = client_returning([])
    with structlog.testing.capture_logs() as logs:
        await rest_on(Clock(), client).market_details()
    entry = next(e for e in logs if e["event"] == "lighter.rest")
    assert entry["endpoint"] == "/api/v1/orderBookDetails"
    assert entry["status"] == 200
    assert isinstance(entry["ms"], int)
