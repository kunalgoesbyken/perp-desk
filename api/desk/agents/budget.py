import asyncio
from dataclasses import dataclass

from desk.config import Budget, Prices

CHARS_PER_TOKEN = 4


class BudgetExceeded(Exception):
    pass


def estimate_tokens(text: str) -> int:
    return -(-len(text) // CHARS_PER_TOKEN)


def cost_usd(price: Prices, tokens_in: int, tokens_out: int) -> float:
    return (tokens_in * price.input_per_m + tokens_out * price.output_per_m) / 1_000_000


@dataclass(frozen=True)
class Reservation:
    tokens: int
    usd: float
    price: Prices


class RunBudget:
    def __init__(self, limits: Budget) -> None:
        self.limits = limits
        self.tokens_in = 0
        self.tokens_out = 0
        self.usd = 0.0
        self._reserved_tokens = 0
        self._reserved_usd = 0.0
        self._lock = asyncio.Lock()

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out

    async def reserve(self, est_in_tokens: int, max_out_tokens: int, price: Prices) -> Reservation:
        reservation = Reservation(
            tokens=est_in_tokens + max_out_tokens,
            usd=cost_usd(price, est_in_tokens, max_out_tokens),
            price=price,
        )
        async with self._lock:
            tokens = self.tokens + self._reserved_tokens + reservation.tokens
            usd = self.usd + self._reserved_usd + reservation.usd
            if tokens > self.limits.max_tokens_per_run:
                raise BudgetExceeded(f"tokens {tokens} would exceed {self.limits.max_tokens_per_run}")
            if usd > self.limits.max_usd_per_run:
                raise BudgetExceeded(f"usd {usd:.6f} would exceed {self.limits.max_usd_per_run}")
            self._reserved_tokens += reservation.tokens
            self._reserved_usd += reservation.usd
        return reservation

    async def settle(self, reservation: Reservation, actual_in: int, actual_out: int) -> float:
        spent = cost_usd(reservation.price, actual_in, actual_out)
        async with self._lock:
            self._reserved_tokens -= reservation.tokens
            self._reserved_usd -= reservation.usd
            self.tokens_in += actual_in
            self.tokens_out += actual_out
            self.usd += spent
        return spent
