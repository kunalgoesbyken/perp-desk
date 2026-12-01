import asyncio
import json
import os
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from uuid import UUID

import httpx
import openai
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ValidationError
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_random_exponential

from desk import config, obs, settings
from desk.agents.budget import RunBudget, estimate_tokens
from desk.agents.schemas import strict_json_schema
from desk.config import ModelEntry, ModelsFile, Prices, Provider

RATE_WINDOW_S = 60.0
RETRYABLE = (openai.RateLimitError, openai.InternalServerError, openai.APIConnectionError)

JSON_OBJECT_INSTRUCTION = "Reply with one json object that matches this JSON schema and nothing else:\n"
PROMPTED_INSTRUCTION = (
    "Reply with one JSON object inside a ```json fenced block that matches this JSON schema "
    "and nothing else:\n"
)
REPAIR_INSTRUCTION = (
    "Your reply failed validation:\n{problem}\nReply again with only the corrected JSON object."
)
EMPTY_REPLY = "(no reply)"


class ModelNotConfigured(Exception):
    pass


class UnknownModelPrice(KeyError):
    pass


@dataclass(frozen=True)
class LlmCall:
    run_id: UUID | None
    chat_session: str | None
    node: str
    provider: str
    model: str
    attempt: int
    output_mode: str
    request: dict
    response: str | None
    ok: bool
    error: str | None
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int


Recorder = Callable[[LlmCall], Awaitable[None]]


@dataclass
class CallContext:
    node: str
    profile: str
    budget: RunBudget
    record: Recorder
    run_id: UUID | None = None
    chat_session: str | None = None
    secrets: tuple[str, ...] = ()
    models: ModelsFile = field(default_factory=config.models)


@dataclass(frozen=True)
class StructuredResult[T: BaseModel]:
    value: T
    degraded: bool
    model: str | None
    attempts: int
    tokens_in: int
    tokens_out: int
    cost_usd: float


def db_recorder(connection: Callable[[], AbstractAsyncContextManager[AsyncConnection]]) -> Recorder:
    async def record(call: LlmCall) -> None:
        async with connection() as conn:
            await conn.execute(
                """
                insert into desk.llm_calls
                  (run_id, chat_session, node, provider, model, attempt, output_mode, request,
                   response, ok, error, tokens_in, tokens_out, cost_usd, latency_ms)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    call.run_id,
                    call.chat_session,
                    call.node,
                    call.provider,
                    call.model,
                    call.attempt,
                    call.output_mode,
                    Jsonb(call.request),
                    call.response,
                    call.ok,
                    call.error,
                    call.tokens_in,
                    call.tokens_out,
                    call.cost_usd,
                    call.latency_ms,
                ),
            )
            await conn.commit()

    return record


class RateLimiter:
    def __init__(self, rpm: int, window_s: float = RATE_WINDOW_S) -> None:
        self.rpm = rpm
        self.window_s = window_s
        self._stamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._stamps and self._stamps[0] <= now - self.window_s:
                    self._stamps.popleft()
                if len(self._stamps) < self.rpm:
                    self._stamps.append(now)
                    return
                await asyncio.sleep(self._stamps[0] + self.window_s - now)


_limiters: dict[str, RateLimiter] = {}
_clients: dict[tuple[str, str, float], openai.AsyncOpenAI] = {}


def limiter_for(model: str, rpm: int) -> RateLimiter:
    if model not in _limiters:
        _limiters[model] = RateLimiter(rpm)
    return _limiters[model]


def price_for(models: ModelsFile, name: str) -> Prices:
    try:
        return models.models[name].prices
    except KeyError:
        raise UnknownModelPrice(f"no price entry for model {name}") from None


def extract_json_object(text: str) -> dict:
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            start = text.find("{", start + 1)
            continue
        if isinstance(value, dict):
            return value
        start = text.find("{", start + 1)
    raise ValueError("no JSON object found in the reply")


def _problem(error: ValueError) -> str:
    if not isinstance(error, ValidationError):
        return str(error)
    return "\n".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'root'}: {e['msg']}"
        for e in error.errors(include_url=False, include_input=False)
    )


def _api_key(provider: Provider, profile: str) -> str:
    key = os.environ.get(provider.api_key_env)
    if not key:
        secret = getattr(settings.get(), provider.api_key_env.lower(), None)
        key = secret.get_secret_value() if secret else None
    if not key:
        raise ModelNotConfigured(f"set {provider.api_key_env} ({profile})")
    return key


def _client(provider: Provider, key: str, timeout_s: float) -> openai.AsyncOpenAI:
    cache_key = (provider.base_url, key, timeout_s)
    if cache_key not in _clients:
        _clients[cache_key] = openai.AsyncOpenAI(
            base_url=provider.base_url,
            api_key=key,
            max_retries=0,
            timeout=timeout_s,
            http_client=httpx.AsyncClient(timeout=timeout_s),
        )
    return _clients[cache_key]


def _prepare(mode: str, schema: type[BaseModel], messages: list[dict]) -> tuple[list[dict], dict]:
    if mode == "json_schema":
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": schema.__name__, "strict": True, "schema": strict_json_schema(schema)},
        }
        return list(messages), {"response_format": response_format}
    schema_text = json.dumps(strict_json_schema(schema))
    if mode == "json_object":
        system = {"role": "system", "content": JSON_OBJECT_INSTRUCTION + schema_text}
        return [system, *messages], {"response_format": {"type": "json_object"}}
    return [*messages, {"role": "user", "content": PROMPTED_INSTRUCTION + schema_text}], {}


@dataclass
class _Completion:
    attempt: int
    model: str
    provider: str
    mode: str
    request: dict
    text: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0


@dataclass
class _Call:
    ctx: CallContext
    schema: type[BaseModel]
    scrub: Callable[[object], object]
    attempt: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0

    async def record(self, c: _Completion, *, ok: bool, error: str | None = None) -> None:
        await self.ctx.record(
            LlmCall(
                run_id=self.ctx.run_id,
                chat_session=self.ctx.chat_session,
                node=self.ctx.node,
                provider=c.provider,
                model=c.model,
                attempt=c.attempt,
                output_mode=c.mode,
                request=c.request,
                response=self.scrub(c.text) if c.text is not None else None,
                ok=ok,
                error=self.scrub(error) if error is not None else None,
                tokens_in=c.tokens_in,
                tokens_out=c.tokens_out,
                cost_usd=c.cost_usd,
                latency_ms=c.latency_ms,
            )
        )


def _scrubber(secrets: list[str]) -> Callable[[object], object]:
    processor = obs.redactor(secrets)
    return lambda value: processor(None, "", {"v": value})["v"]


async def _request(
    call: _Call, name: str, entry: ModelEntry, provider: Provider, key: str, thread: list[dict], extra: dict
) -> _Completion:
    ctx = call.ctx
    call.attempt += 1
    body = {
        "model": name,
        "messages": thread,
        entry.max_tokens_param: entry.max_output_tokens,
        "extra_body": entry.extra_body,
        **extra,
    }
    params = {k: v for k, v in body.items() if k != "messages"}
    completion = _Completion(
        attempt=call.attempt,
        model=name,
        provider=entry.provider,
        mode=entry.output_mode,
        request=call.scrub({"messages": thread, "params": params}),
    )
    est_in = estimate_tokens("".join(str(m["content"]) for m in thread))
    reservation = await ctx.budget.reserve(est_in, entry.max_output_tokens, entry.prices)
    await limiter_for(name, entry.rpm).acquire()
    started = time.monotonic()
    client = _client(provider, key, ctx.models.client.timeout_s)
    try:
        response = await client.chat.completions.create(**body)
    except openai.APIError as error:
        await ctx.budget.settle(reservation, 0, 0)
        completion.latency_ms = round((time.monotonic() - started) * 1000)
        await call.record(completion, ok=False, error=f"{type(error).__name__}: {error}")
        raise
    completion.latency_ms = round((time.monotonic() - started) * 1000)
    completion.text = (response.choices[0].message.content if response.choices else None) or ""
    usage = response.usage
    completion.tokens_in = usage.prompt_tokens if usage else est_in
    completion.tokens_out = usage.completion_tokens if usage else estimate_tokens(completion.text)
    completion.cost_usd = await ctx.budget.settle(reservation, completion.tokens_in, completion.tokens_out)
    call.tokens_in += completion.tokens_in
    call.tokens_out += completion.tokens_out
    call.cost_usd += completion.cost_usd
    return completion


async def _complete(
    call: _Call, name: str, entry: ModelEntry, provider: Provider, key: str, thread: list[dict], extra: dict
) -> _Completion:
    cfg = call.ctx.models.client
    retrying = AsyncRetrying(
        stop=stop_after_attempt(cfg.max_attempts),
        wait=wait_random_exponential(multiplier=cfg.backoff_base_s, max=cfg.backoff_max_s),
        retry=retry_if_exception_type(RETRYABLE),
        reraise=True,
    )
    async for attempt in retrying:
        with attempt:
            return await _request(call, name, entry, provider, key, thread, extra)
    raise AssertionError("unreachable")


async def _try_model(call: _Call, name: str, key: str, messages: list[dict]) -> BaseModel | None:
    models = call.ctx.models
    entry = models.models[name]
    provider = models.providers[entry.provider]
    thread, extra = _prepare(entry.output_mode, call.schema, messages)
    for _ in range(models.client.max_repairs + 1):
        try:
            completion = await _complete(call, name, entry, provider, key, thread, extra)
        except openai.APIError:
            return None
        try:
            value = call.schema.model_validate(extract_json_object(completion.text or ""))
        except ValueError as error:
            problem = _problem(error)
            await call.record(completion, ok=False, error=problem)
            thread = [
                *thread,
                {"role": "assistant", "content": completion.text or EMPTY_REPLY},
                {"role": "user", "content": REPAIR_INSTRUCTION.format(problem=problem)},
            ]
            continue
        await call.record(completion, ok=True)
        return value
    return None


async def structured[T: BaseModel](
    role: str, schema: type[T], messages: list[dict], *, ctx: CallContext, default: T
) -> StructuredResult[T]:
    models = ctx.models
    chain = list(dict.fromkeys(models.profiles[ctx.profile].chain(role)))
    keys = {}
    for name in chain:
        price_for(models, name)
        keys[name] = _api_key(models.providers[models.models[name].provider], ctx.profile)
    call = _Call(ctx=ctx, schema=schema, scrub=_scrubber([*ctx.secrets, *keys.values()]))
    for name in chain:
        value = await _try_model(call, name, keys[name], messages)
        if value is not None:
            return StructuredResult(
                value, False, name, call.attempt, call.tokens_in, call.tokens_out, call.cost_usd
            )
    return StructuredResult(default, True, None, call.attempt, call.tokens_in, call.tokens_out, call.cost_usd)
