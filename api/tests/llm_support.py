import json
from collections.abc import Callable

import httpx

from desk import config
from desk.agents.budget import RunBudget
from desk.agents.llm import CallContext, LlmCall
from desk.agents.schemas import ResearchVerdict

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"

GOOD_VERDICT = {
    "stance": "long",
    "conviction": 0.7,
    "deciding_evidence": ["funding flipped"],
    "rationale": "ok",
}
BAD_VERDICT = {"stance": "none", "conviction": 0.9, "deciding_evidence": [], "rationale": "ok"}
SAFE_DEFAULT = ResearchVerdict(
    stance="none", conviction=0.0, deciding_evidence=["llm unavailable"], rationale="degraded"
)
MESSAGES = [
    {"role": "system", "content": "you are the research manager"},
    {"role": "user", "content": "decide"},
]


def completion(text: str | None, tokens_in: int = 100, tokens_out: int = 20) -> httpx.Response:
    body = {
        "id": "cmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
        "usage": {
            "prompt_tokens": tokens_in,
            "completion_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
        },
    }
    return httpx.Response(200, json=body)


def reply(payload: dict, tokens_in: int = 100, tokens_out: int = 20) -> httpx.Response:
    return completion(json.dumps(payload), tokens_in, tokens_out)


def models_file(edit: Callable[[dict], None] | None = None) -> config.ModelsFile:
    data = config.models().model_dump()
    data["client"].update(backoff_base_s=0.001, backoff_max_s=0.002)
    if edit:
        edit(data)
    return config.ModelsFile.model_validate(data)


def chain_of(profile: str, *names: str) -> Callable[[dict], None]:
    def edit(data: dict) -> None:
        data["profiles"][profile]["default"] = names[0]
        data["profiles"][profile]["fallbacks"] = list(names[1:])

    return edit


class Recorded:
    def __init__(self) -> None:
        self.calls: list[LlmCall] = []

    async def __call__(self, call: LlmCall) -> None:
        self.calls.append(call)


def make_ctx(
    profile: str = "free",
    models: config.ModelsFile | None = None,
    recorder: Recorded | None = None,
    **kwargs: object,
) -> tuple[CallContext, Recorded]:
    models = models or models_file()
    recorder = recorder or Recorded()
    ctx = CallContext(
        node="research_mgr",
        profile=profile,
        budget=RunBudget(models.profiles[profile].budget),
        record=recorder,
        models=models,
        **kwargs,
    )
    return ctx, recorder


def sent(call: object) -> dict:
    return json.loads(call.request.content)
