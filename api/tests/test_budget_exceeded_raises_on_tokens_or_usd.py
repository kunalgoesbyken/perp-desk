import pytest

from desk.agents.budget import BudgetExceeded, RunBudget
from desk.config import Budget, Prices

PAID = Prices(input_per_m=0.30, output_per_m=1.20)
FREE = Prices(input_per_m=0, output_per_m=0)


async def test_exceeding_the_token_budget_raises() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=1000, max_usd_per_run=1))
    await budget.reserve(400, 400, PAID)

    with pytest.raises(BudgetExceeded, match="tokens"):
        await budget.reserve(100, 101, PAID)


async def test_exceeding_the_usd_budget_raises_on_the_paid_tier() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=10_000_000, max_usd_per_run=0.05))

    with pytest.raises(BudgetExceeded, match="usd"):
        await budget.reserve(100_000, 40_000, PAID)


async def test_the_free_tier_never_trips_the_usd_check() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=1000, max_usd_per_run=0))

    reservation = await budget.reserve(500, 500, FREE)

    assert reservation.usd == 0
    with pytest.raises(BudgetExceeded, match="tokens"):
        await budget.reserve(1, 0, FREE)
