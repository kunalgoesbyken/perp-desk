import respx
from llm_support import (
    DEEPSEEK_URL,
    GOOD_VERDICT,
    MESSAGES,
    SAFE_DEFAULT,
    chain_of,
    make_ctx,
    models_file,
    reply,
    sent,
)

from desk.agents.llm import structured
from desk.agents.schemas import ResearchVerdict


async def test_deepseek_sends_json_object_with_thinking_disabled(llm_env: None) -> None:
    ctx, recorded = make_ctx("paid", models=models_file(chain_of("paid", "deepseek-flash")))
    with respx.mock() as router:
        route = router.post(DEEPSEEK_URL).mock(return_value=reply(GOOD_VERDICT, 800, 120))
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    request = route.calls[0].request
    body = sent(route.calls[0])
    assert request.headers["authorization"] == "Bearer deepseek-test-key-123456"
    assert body["model"] == "deepseek-flash"
    assert body["thinking"] == {"type": "disabled"}
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 1500
    assert "max_completion_tokens" not in body
    assert body["messages"][0]["role"] == "system"
    assert "json" in body["messages"][0]["content"].lower()
    assert result.degraded is False
    assert result.cost_usd > 0
    assert recorded.calls[0].request["params"]["extra_body"] == {"thinking": {"type": "disabled"}}
