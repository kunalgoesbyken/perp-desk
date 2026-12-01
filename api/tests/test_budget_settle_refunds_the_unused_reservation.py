import pytest

from desk.agents.budget import BudgetExceeded, RunBudget
from desk.config import Budget, Prices

PAID = Prices(input_per_m=0.30, output_per_m=1.20)


async def test_settle_refunds_the_unused_reservation_and_counts_actuals() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=1000, max_usd_per_run=1))
    first = await budget.reserve(400, 500, PAID)
    with pytest.raises(BudgetExceeded):
        await budget.reserve(100, 100, PAID)

    spent = await budget.settle(first, 300, 50)

    assert spent == pytest.approx((300 * 0.30 + 50 * 1.20) / 1e6)
    assert (budget.tokens_in, budget.tokens_out, budget.tokens) == (300, 50, 350)
    await budget.reserve(100, 100, PAID)


async def test_a_failed_attempt_settled_at_zero_releases_everything() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=1000, max_usd_per_run=1))
    reservation = await budget.reserve(500, 500, PAID)

    await budget.settle(reservation, 0, 0)

    assert budget.tokens == 0
    assert budget.usd == 0
    await budget.reserve(500, 500, PAID)


async def test_settled_actuals_above_the_reservation_still_count_against_later_reservations() -> None:
    budget = RunBudget(Budget(max_tokens_per_run=1000, max_usd_per_run=1))
    reservation = await budget.reserve(100, 100, PAID)

    await budget.settle(reservation, 600, 300)

    with pytest.raises(BudgetExceeded):
        await budget.reserve(50, 51, PAID)
