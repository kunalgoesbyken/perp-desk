import respx
from llm_support import (
    GEMINI_URL,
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


async def test_json_schema_mode_sends_a_strict_flat_response_format(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(chain_of("free", "gemini-3.5-flash-lite")))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=reply(GOOD_VERDICT))
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    body = sent(route.calls[0])
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["strict"] is True
    schema = fmt["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == list(schema["properties"])
    assert body["max_completion_tokens"] == 1500
    assert body["model"] == "gemini-3.5-flash-lite"
    assert route.calls[0].request.headers["authorization"] == "Bearer gemini-test-key-123456"
    assert result.value == ResearchVerdict(**GOOD_VERDICT)
    assert result.degraded is False
    assert [c.output_mode for c in recorded.calls] == ["json_schema"]
