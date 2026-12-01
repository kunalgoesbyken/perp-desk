import asyncio

from desk.agents.budget import BudgetExceeded, RunBudget
from desk.config import Budget, Prices

FREE = Prices(input_per_m=0, output_per_m=0)


async def test_budget_parallel_reservations_never_oversubscribe() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=1000, max_usd_per_run=0))

    results = await asyncio.gather(
        *(budget.reserve(200, 300, FREE) for _ in range(3)), return_exceptions=True
    )

    granted = [r for r in results if not isinstance(r, BaseException)]
    refused = [r for r in results if isinstance(r, BudgetExceeded)]
    assert len(granted) == 2
    assert len(refused) == 1
    assert sum(r.tokens for r in granted) <= 1000


async def test_many_small_parallel_reservations_stop_exactly_at_the_cap() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=1000, max_usd_per_run=0))

    results = await asyncio.gather(*(budget.reserve(5, 5, FREE) for _ in range(250)), return_exceptions=True)

    assert sum(not isinstance(r, BaseException) for r in results) == 100
