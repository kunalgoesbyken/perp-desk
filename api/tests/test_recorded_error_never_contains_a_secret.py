import httpx
import pytest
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
)

from desk.agents.llm import structured
from desk.agents.schemas import ResearchVerdict

KEY = "gemini-test-key-123456"
OPERATOR_SECRET = "operator-session-secret"


@pytest.mark.parametrize("status", [401, 503])
async def test_recorded_error_never_contains_a_secret(llm_env: None, status: int) -> None:
    ctx, recorded = make_ctx(
        models=models_file(chain_of("free", "gemini-3.5-flash-lite")), secrets=(OPERATOR_SECRET,)
    )
    message = f"API key {KEY} is invalid, see ?key={KEY} and {OPERATOR_SECRET}"
    with respx.mock() as router:
        router.post(GEMINI_URL).mock(
            side_effect=[httpx.Response(status, json={"error": {"message": message}}), reply(GOOD_VERDICT)]
        )
        await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    errors = [c.error for c in recorded.calls if c.error]
    assert errors
    for error in errors:
        assert KEY not in error
        assert OPERATOR_SECRET not in error
    assert "***" in errors[0]


async def test_a_validation_error_echoing_a_secret_is_masked_in_the_recorded_error(llm_env: None) -> None:
    ctx, recorded = make_ctx(models=models_file(chain_of("free", "gemini-3.5-flash-lite")))
    leaky = {**BAD_VERDICT, "stance": f"none {KEY}"}
    with respx.mock() as router:
        router.post(GEMINI_URL).mock(side_effect=[reply(leaky), reply(GOOD_VERDICT)])
        await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert KEY not in "".join(c.error or "" for c in recorded.calls)
    assert KEY not in "".join(c.response or "" for c in recorded.calls)
