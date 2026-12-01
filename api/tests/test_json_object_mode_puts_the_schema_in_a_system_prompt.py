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


def _json_object_gemini(data: dict) -> None:
    chain_of("free", "gemini-3.5-flash-lite")(data)
    data["models"]["gemini-3.5-flash-lite"]["output_mode"] = "json_object"


async def test_json_object_mode_puts_the_schema_in_a_system_prompt(llm_env: None) -> None:
    ctx, _ = make_ctx(models=models_file(_json_object_gemini))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=reply(GOOD_VERDICT))
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    body = sent(route.calls[0])
    assert body["response_format"] == {"type": "json_object"}
    system = body["messages"][0]
    assert system["role"] == "system"
    assert "json" in system["content"].lower()
    assert "deciding_evidence" in system["content"]
    assert body["messages"][1:] == MESSAGES
    assert result.degraded is False
