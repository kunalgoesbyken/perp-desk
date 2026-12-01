import json

import respx
from llm_support import GEMINI_URL, GOOD_VERDICT, SAFE_DEFAULT, chain_of, completion, make_ctx, models_file

from desk.agents.llm import structured
from desk.agents.schemas import ResearchVerdict

LEAKED_KEY = "gemini-test-key-123456"
OPERATOR_SECRET = "operator-session-secret"


async def test_recorded_request_never_contains_a_secret(llm_env: None) -> None:
    ctx, recorded = make_ctx(
        models=models_file(chain_of("free", "gemini-3.5-flash-lite")), secrets=(OPERATOR_SECRET,)
    )
    messages = [
        {"role": "system", "content": f"debug key {LEAKED_KEY}"},
        {"role": "user", "content": f"cookie {OPERATOR_SECRET} please decide"},
    ]
    echoed = json.dumps({**GOOD_VERDICT, "rationale": f"saw {LEAKED_KEY}"})
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=completion(echoed))
        await structured("research_mgr", ResearchVerdict, messages, ctx=ctx, default=SAFE_DEFAULT)

    assert LEAKED_KEY.encode() in route.calls[0].request.content
    dumped = json.dumps([(c.request, c.response, c.error) for c in recorded.calls])
    assert LEAKED_KEY not in dumped
    assert OPERATOR_SECRET not in dumped
    assert "***" in dumped
    assert "authorization" not in dumped.lower()
