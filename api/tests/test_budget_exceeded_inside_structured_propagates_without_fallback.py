import pytest
import respx
from llm_support import (
    BAD_VERDICT,
    GEMINI_URL,
    MESSAGES,
    SAFE_DEFAULT,
    make_ctx,
    models_file,
    reply,
)

from desk.agents.budget import BudgetExceeded
from desk.agents.llm import structured
from desk.agents.schemas import ResearchVerdict


def _tiny_budget(data: dict) -> None:
    data["profiles"]["free"]["budget"]["max_tokens_per_run"] = 3000


async def test_repairs_and_fallbacks_count_and_budget_exceeded_propagates(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(_tiny_budget))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=reply(BAD_VERDICT, 1400, 100))
        with pytest.raises(BudgetExceeded):
            await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert route.call_count == 1
    assert len(recorded.calls) == 1
    assert ctx.budget.tokens == 1500
