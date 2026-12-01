import respx
from llm_support import (
    BAD_VERDICT,
    GEMINI_URL,
    GOOD_VERDICT,
    MESSAGES,
    SAFE_DEFAULT,
    chain_of,
    completion,
    make_ctx,
    models_file,
    reply,
    sent,
)

from desk.agents.llm import structured
from desk.agents.schemas import ResearchVerdict


async def test_invalid_reply_is_repaired_with_the_errors_fed_back(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(chain_of("free", "gemini-3.5-flash-lite")))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(side_effect=[reply(BAD_VERDICT), reply(GOOD_VERDICT)])
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    second = sent(route.calls[1])["messages"]
    assert second[-2]["role"] == "assistant"
    assert second[-1]["role"] == "user"
    assert "conviction below 0.35" in second[-1]["content"]
    assert result.value == ResearchVerdict(**GOOD_VERDICT)
    assert result.degraded is False
    assert [(c.attempt, c.ok) for c in recorded.calls] == [(1, False), (2, True)]
    assert "conviction below 0.35" in recorded.calls[0].error


async def test_empty_and_non_json_replies_are_repaired_too(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(chain_of("free", "gemini-3.5-flash-lite")))
    with respx.mock() as router:
        router.post(GEMINI_URL).mock(
            side_effect=[completion(None), completion("I cannot say"), reply(GOOD_VERDICT)]
        )
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert result.degraded is False
    assert [c.ok for c in recorded.calls] == [False, False, True]
    assert "no JSON object" in recorded.calls[0].error


async def test_a_reply_with_extra_fields_is_rejected_and_repaired(llm_env: None) -> None:
    ctx, _ = make_ctx(models=models_file(chain_of("free", "gemini-3.5-flash-lite")))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(
            side_effect=[reply({**GOOD_VERDICT, "surprise": 1}), reply(GOOD_VERDICT)]
        )
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert "surprise" in sent(route.calls[1])["messages"][-1]["content"]
    assert result.degraded is False
