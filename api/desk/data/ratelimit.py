import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable

WINDOW_S = 60.0


class RateLimiter:
    def __init__(
        self,
        requests_per_min: int,
        cooldown_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._limit = requests_per_min
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._sleep = sleep
        self._stamps: deque[float] = deque()
        self._cooldown_until = 0.0
        self._high: deque[asyncio.Future[None]] = deque()
        self._low: deque[asyncio.Future[None]] = deque()
        self._pump_task: asyncio.Task[None] | None = None

    async def acquire(self, *, priority: bool = False) -> None:
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        (self._high if priority else self._low).append(waiter)
        if self._pump_task is None or self._pump_task.done():
            self._pump_task = asyncio.create_task(self._pump())
        await waiter

    def cooldown(self) -> None:
        self._cooldown_until = self._clock() + self._cooldown_s

    def _delay(self) -> float:
        now = self._clock()
        while self._stamps and now - self._stamps[0] >= WINDOW_S:
            self._stamps.popleft()
        delay = max(0.0, self._cooldown_until - now)
        if len(self._stamps) >= self._limit:
            delay = max(delay, self._stamps[0] + WINDOW_S - now)
        return delay

    async def _pump(self) -> None:
        while self._high or self._low:
            queue = self._high or self._low
            if queue[0].cancelled():
                queue.popleft()
                continue
            delay = self._delay()
            if delay > 0:
                await self._sleep(delay)
                continue
            self._stamps.append(self._clock())
            queue.popleft().set_result(None)
