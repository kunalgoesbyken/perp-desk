import asyncio

import pytest

from desk.data.ratelimit import RateLimiter


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def make(limit: int = 45, cooldown: float = 60.0) -> tuple[RateLimiter, FakeTime]:
    t = FakeTime()
    return RateLimiter(limit, cooldown, clock=t.clock, sleep=t.sleep), t


async def test_requests_under_the_limit_do_not_wait() -> None:
    limiter, t = make()
    for _ in range(45):
        await limiter.acquire()
    assert t.sleeps == []


async def test_request_past_the_limit_waits_for_the_oldest_stamp_to_age_out() -> None:
    limiter, t = make(limit=45)
    for _ in range(45):
        await limiter.acquire()
    start = t.now
    await limiter.acquire()
    assert t.now - start == pytest.approx(60.0)


async def test_no_rolling_minute_ever_holds_more_than_the_limit() -> None:
    limiter, t = make(limit=5)
    stamps = []
    for _ in range(23):
        await limiter.acquire()
        stamps.append(t.now)
    for s in stamps:
        assert sum(1 for x in stamps if s <= x < s + 60) <= 5


@pytest.mark.parametrize("cooldown_after", [1, 3])
async def test_a_throttled_response_makes_every_caller_wait_the_cooldown(cooldown_after: int) -> None:
    limiter, t = make(cooldown=60.0)
    for _ in range(cooldown_after):
        await limiter.acquire()
    limiter.cooldown()
    start = t.now
    await asyncio.gather(limiter.acquire(), limiter.acquire(priority=True))
    assert t.now - start >= 60.0


async def test_priority_caller_is_served_before_queued_normal_callers() -> None:
    limiter, _ = make(limit=1)
    await limiter.acquire()
    order: list[str] = []

    async def call(name: str, priority: bool) -> None:
        await limiter.acquire(priority=priority)
        order.append(name)

    tasks = [asyncio.create_task(call(f"n{i}", False)) for i in range(5)]
    await asyncio.sleep(0)
    tasks.append(asyncio.create_task(call("kill", True)))
    await asyncio.gather(*tasks)
    assert order[0] == "kill"
    assert order[1:] == [f"n{i}" for i in range(5)]


async def test_a_cancelled_waiter_does_not_burn_a_slot() -> None:
    limiter, t = make(limit=1)
    await limiter.acquire()
    doomed = asyncio.create_task(limiter.acquire())
    await asyncio.sleep(0)
    doomed.cancel()
    start = t.now
    await limiter.acquire()
    assert t.now - start == pytest.approx(60.0)
