import asyncio
import time

import pytest

from desk.agents import llm
from desk.data import ratelimit
from desk.data.ratelimit import RateLimiter


async def test_rate_limiter_spaces_calls_inside_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ratelimit, "WINDOW_S", 0.3)
    limiter = RateLimiter(3, 0)
    stamps: list[float] = []

    async def call() -> None:
        await limiter.acquire()
        stamps.append(time.monotonic())

    start = time.monotonic()
    await asyncio.gather(*(call() for _ in range(6)))

    stamps.sort()
    assert stamps[2] - start < 0.1
    assert stamps[3] - stamps[0] >= 0.28
    assert stamps[5] - stamps[2] >= 0.28
    for i in range(len(stamps) - 3):
        assert stamps[i + 3] - stamps[i] >= 0.28


async def test_rate_limiter_is_shared_per_model_across_callers() -> None:
    llm._limiters.clear()
    assert llm.limiter_for("m", 5) is llm.limiter_for("m", 5)
    assert llm.limiter_for("m", 5) is not llm.limiter_for("other", 5)
