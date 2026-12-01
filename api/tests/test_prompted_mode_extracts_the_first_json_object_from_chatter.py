import json

import pytest
import respx
from llm_support import (
    GEMINI_URL,
    GOOD_VERDICT,
    MESSAGES,
    SAFE_DEFAULT,
    chain_of,
    completion,
    make_ctx,
    models_file,
    sent,
)

from desk.agents.llm import extract_json_object, structured
from desk.agents.schemas import ResearchVerdict

FENCED = "Sure, here you go:\n```json\n" + json.dumps(GOOD_VERDICT) + "\n```\nHope that helps {really}."


async def test_prompted_mode_extracts_the_first_json_object_from_chatter(llm_env: None) -> None:
    ctx, _ = make_ctx(models=models_file(chain_of("free", "gemma-4-31b-it")))
    with respx.mock() as router:
        route = router.post(GEMINI_URL).mock(return_value=completion(FENCED))
        result = await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    body = sent(route.calls[0])
    assert "response_format" not in body
    assert "```json" in body["messages"][-1]["content"]
    assert result.value == ResearchVerdict(**GOOD_VERDICT)
    assert result.model == "gemma-4-31b-it"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"a": 1}', {"a": 1}),
        ('noise {not json} {"a": {"b": 2}} tail', {"a": {"b": 2}}),
        ('[1, 2] then {"a": 1}', {"a": 1}),
        ('{"a": "}"} trailing', {"a": "}"}),
    ],
)
def test_extraction_skips_unparseable_braces(text: str, expected: dict) -> None:
    assert extract_json_object(text) == expected


@pytest.mark.parametrize("text", ["", "no braces", "{unclosed", "[1, 2]"])
def test_extraction_rejects_text_without_an_object(text: str) -> None:
    with pytest.raises(ValueError, match="no JSON object"):
        extract_json_object(text)
