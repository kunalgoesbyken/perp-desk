import pytest
import respx
from llm_support import GEMINI_URL, GOOD_VERDICT, MESSAGES, SAFE_DEFAULT, make_ctx, reply

from desk import settings
from desk.agents.llm import ModelNotConfigured, structured
from desk.agents.schemas import ResearchVerdict


async def test_missing_api_key_raises_model_not_configured_before_any_call(
    llm_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.chdir(tmp_path)
    settings.get.cache_clear()
    ctx, recorded = make_ctx()
    with respx.mock(assert_all_called=False) as router:
        route = router.post(GEMINI_URL).mock(return_value=reply(GOOD_VERDICT))
        with pytest.raises(ModelNotConfigured, match=r"set GEMINI_API_KEY \(free\)"):
            await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert route.call_count == 0
    assert recorded.calls == []
    assert ctx.budget.tokens == 0


async def test_the_key_is_also_read_from_the_dotenv_settings(
    llm_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("GEMINI_API_KEY=from-dotenv-key-1234\n", encoding="utf-8")
    settings.get.cache_clear()
    ctx, _ = make_ctx()
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=reply(GOOD_VERDICT))
        await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    assert route.calls[0].request.headers["authorization"] == "Bearer from-dotenv-key-1234"
