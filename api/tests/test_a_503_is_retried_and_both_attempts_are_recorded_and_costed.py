import httpx
import pytest
import respx
from llm_support import (
    DEEPSEEK_URL,
    GEMINI_URL,
    GOOD_VERDICT,
    MESSAGES,
    SAFE_DEFAULT,
    chain_of,
    make_ctx,
    models_file,
    reply,
)

from desk.agents.llm import structured
from desk.agents.schemas import ResearchVerdict


async def test_a_503_is_retried_and_both_attempts_are_recorded_and_costed(llm_env: None) -> None:
    ctx, recorded = make_ctx("paid", models=models_file(chain_of("paid", "deepseek-flash")))
    with respx.mock() as router:
        router.post(DEEPSEEK_URL).mock(
            side_effect=[
                httpx.Response(503, json={"error": {"message": "busy"}}),
                reply(GOOD_VERDICT, 1000, 200),
            ]
        )
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    failed, ok = recorded.calls
    assert (failed.attempt, failed.ok, failed.cost_usd, failed.tokens_in) == (1, False, 0, 0)
    assert "InternalServerError" in failed.error
    assert (ok.attempt, ok.ok, ok.tokens_in, ok.tokens_out) == (2, True, 1000, 200)
    assert ok.cost_usd == pytest.approx(1000 * 0.30 / 1e6 + 200 * 1.20 / 1e6)
    assert result.cost_usd == pytest.approx(ok.cost_usd)
    assert ctx.budget.usd == pytest.approx(ok.cost_usd)
    assert result.degraded is False


async def test_a_timeout_is_retried_like_a_503(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(chain_of("free", "gemini-3.5-flash-lite")))
    with respx.mock() as router:
        router.post(GEMINI_URL).mock(side_effect=[httpx.ReadTimeout("slow"), reply(GOOD_VERDICT)])
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert [c.ok for c in recorded.calls] == [False, True]
    assert "APITimeoutError" in recorded.calls[0].error
    assert result.degraded is False


async def test_a_429_that_never_clears_exhausts_retries_then_uses_the_next_model(llm_env: None) -> None:
    ctx, recorded = make_ctx(
        models=models_file(chain_of("free", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"))
    )
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(
            side_effect=lambda request: (
                httpx.Response(429, json={"error": {"message": "quota"}})
                if b"3.5-flash-lite" in request.content
                else reply(GOOD_VERDICT)
            )
        )
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert len(route.calls) == 4
    assert [c.model for c in recorded.calls] == ["gemini-3.5-flash-lite"] * 3 + ["gemini-3.1-flash-lite"]
    assert result.model == "gemini-3.1-flash-lite"


@pytest.mark.parametrize("status", [400, 401, 404])
async def test_a_client_error_is_not_retried_and_falls_to_the_next_model(llm_env: None, status: int) -> None:
    ctx, recorded = make_ctx(
        models=models_file(chain_of("free", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"))
    )
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(
            side_effect=[httpx.Response(status, json={"error": {"message": "no"}}), reply(GOOD_VERDICT)]
        )
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert len(route.calls) == 2
    assert [c.model for c in recorded.calls] == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert result.model == "gemini-3.1-flash-lite"
