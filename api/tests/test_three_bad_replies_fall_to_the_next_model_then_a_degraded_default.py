import respx
from llm_support import (
    BAD_VERDICT,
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

CHAIN = chain_of("free", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite")


async def test_three_bad_replies_fall_to_the_next_model_with_a_fresh_thread(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(CHAIN))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(
            side_effect=[reply(BAD_VERDICT), reply(BAD_VERDICT), reply(BAD_VERDICT), reply(GOOD_VERDICT)]
        )
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert [sent(c)["model"] for c in route.calls] == ["gemini-3.5-flash-lite"] * 3 + [
        "gemini-3.1-flash-lite"
    ]
    assert sent(route.calls[3])["messages"] == MESSAGES
    assert result.model == "gemini-3.1-flash-lite"
    assert result.degraded is False
    assert [c.model for c in recorded.calls][-1] == "gemini-3.1-flash-lite"


async def test_every_model_failing_returns_the_caller_default_flagged_degraded(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(CHAIN))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=reply(BAD_VERDICT))
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert result.degraded is True
    assert result.value is SAFE_DEFAULT
    assert result.model is None
    assert len(route.calls) == 6
    assert result.attempts == 6
    assert [c.attempt for c in recorded.calls] == [1, 2, 3, 4, 5, 6]
    assert not any(c.ok for c in recorded.calls)


async def test_a_model_listed_twice_in_the_chain_is_tried_once(llm_env: None) -> None:
    ctx, _ = make_ctx(models=models_file(chain_of("free", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite")))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=reply(BAD_VERDICT))
        await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert len(route.calls) == 3
