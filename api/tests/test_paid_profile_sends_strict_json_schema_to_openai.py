import pytest
import respx
from llm_support import GOOD_VERDICT, MESSAGES, OPENAI_URL, SAFE_DEFAULT, make_ctx, reply, sent

from desk.agents.llm import structured
from desk.agents.schemas import ResearchVerdict


async def test_paid_profile_sends_strict_json_schema_to_openai(llm_env: None) -> None:
    ctx, _ = make_ctx("paid")
    with respx.mock() as router:
        route = router.post(OPENAI_URL).mock(return_value=reply(GOOD_VERDICT, 800, 120))
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    request = route.calls[0].request
    body = sent(route.calls[0])
    assert request.headers["authorization"] == "Bearer openai-test-key-123456"
    assert body["model"] == "gpt-5.4-nano"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["max_completion_tokens"] == 4000
    assert result.model == "gpt-5.4-nano"
    assert result.cost_usd == pytest.approx((800 * 0.20 + 120 * 1.25) / 1_000_000)
