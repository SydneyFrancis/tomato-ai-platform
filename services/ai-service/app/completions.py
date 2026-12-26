from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
import orjson
import redis.asyncio as aioredis
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import guardrails, sse, trace
from .ab_router import assign_variant
from .cache import CacheKey, SemanticCache
from .config import (
    PLATFORM_TENANT, POLICY_DEFAULT, RETRY_429_DEFAULT_WAIT, RETRY_429_MAX, RETRY_429_MAX_WAIT, TRACE_PREVIEW_CHARS,
)
from .json_validator import build_repair_messages, schema_problem, validate_json_output
from .providers.openai_provider import OpenAIProvider
from .routing import Router
from .schemas import BudgetExceeded, build_provider_body, parse_chat_request
from .stream_guard import StreamGuard
from .tokens import count_messages, cut

log = logging.getLogger(__name__)

T = TypeVar("T")

HEADER_CACHE = "X-Tomato-Cache"
HEADER_PROVIDER = "X-Tomato-Provider"
CACHE_OFF = "off"
CACHE_PROVIDER = "cache"
PROVIDER_ERRORS = (httpx.HTTPStatusError, httpx.RequestError)
# The provider is working and refused this one request, so its circuit breaker does not count it.
REQUEST_REFUSED = {400, 404, 413, 422}
CHAOS_PREFIX = "fail-provider="
CUT_OFF = "length"  # the finish reason of an answer that reached the max_tokens of the request
OUTPUT_REFUSAL = "I'm unable to provide that information."
STREAM_BROKE = sse.encode({"error": {
    "message": "The provider ended the stream early.", "type": "error", "code": "stream_interrupted",
}})


class _RateLimited(Exception):
    pass


class _WrongAnswer(Exception):
    """The answer does not match the JSON schema, not even after a repair."""


@dataclass(frozen=True)
class Call:
    """One admitted request: what was asked, and what its trace says about it."""

    req: dict[str, Any]
    request_id: str
    trace_id: str
    tenant_id: int
    policy: str
    experiment_id: str | None
    variant: str | None
    started: float
    cache_key: CacheKey | None


class CompletionService:
    def __init__(
        self, router: Router, cache: SemanticCache | None, rdb: aioredis.Redis,
        db: async_sessionmaker, guardrails_enabled: bool,
    ):
        self._router = router
        self._cache = cache
        self._rdb = rdb
        self._db = db
        self._guardrails_enabled = guardrails_enabled
        # asyncio keeps only weak references to tasks, so they are held here until they finish.
        self._background: set[asyncio.Task] = set()

    async def handle(self, request: Request) -> JSONResponse | StreamingResponse:
        headers = request.headers
        call, blocked = await self._read(request)
        if blocked:
            return self._refuse(call, 451, "blocked_topic", "Request blocked by content policy.")

        req = call.req
        if req["json_schema"] and (problem := schema_problem(req["json_schema"])):
            return self._refuse(call, 400, "invalid_request", f"The JSON schema is not valid. {problem}")
        budget_header = headers.get("X-Tomato-Budget-Remaining-Tokens", "")
        budget_remaining = int(budget_header) if budget_header.isdigit() else None
        if budget_remaining is not None:
            budget_remaining -= count_messages(req["messages"], req["model"])
            if budget_remaining <= 0:
                return self._refuse(call, 429, "budget_tokens", "Input tokens exceed remaining team budget.")
        try:
            provider_body = build_provider_body(req, budget_remaining, headers.get("X-Tomato-Budget-Policy", "soft"))
        except BudgetExceeded as exc:
            return self._refuse(call, 429, "budget_tokens", str(exc))

        if call.cache_key and (answer := await self._cache.get(call.cache_key, call.tenant_id)):
            return self._cached_response(call, answer)
        return await self._ask_providers(call, provider_body, chaos_fail=_parse_chaos(headers.get("X-Tomato-Chaos", "")))

    async def _read(self, request: Request) -> tuple[Call, bool]:
        """The request without personal data, and whether it is about a blocked topic."""
        started = time.monotonic()
        headers = request.headers
        request_id = headers.get("X-Request-Id", "")
        tenant_id = int(headers.get("X-Tomato-Tenant", PLATFORM_TENANT))
        req = parse_chat_request(orjson.loads(await request.body()))
        experiment_id, variant, overrides = await assign_variant(self._db, tenant_id, request_id)
        req["model"] = self._router.resolve_model(overrides.get("model") or req["model"])

        blocked = False
        if self._guardrails_enabled:
            blocked = guardrails.check_blocked(req["messages"], await self._blocked_topics(tenant_id)) is not None
            req["messages"] = guardrails.redact_messages(req["messages"])

        use_cache = self._cache and tenant_id != PLATFORM_TENANT and headers.get(HEADER_CACHE) != CACHE_OFF
        call = Call(
            req=req, request_id=request_id, trace_id=headers.get("X-Tomato-Trace-Id", ""), tenant_id=tenant_id,
            policy=overrides.get("routing_policy") or headers.get("X-Tomato-Routing-Policy", POLICY_DEFAULT),
            experiment_id=experiment_id, variant=variant, started=started,
            cache_key=CacheKey.of(req) if use_cache else None,
        )
        return call, blocked

    async def _ask_providers(self, call: Call, provider_body: dict, chaos_fail: str | None) -> JSONResponse | StreamingResponse:
        """The first answer that a provider gives, asked in the order of the team's policy."""
        # An answer with a schema is checked, and repaired once, before any of it is sent.
        live = call.req["stream"] and not call.req["json_schema"]
        respond = self._stream_response if live else self._json_response
        wrong_answer = None
        for position, (name, provider) in enumerate(self._router.ordered_providers(call.req["model"], call.policy)):
            if name == chaos_fail or not await self._router.may_call(name):
                continue
            breaker = self._router.breakers[name]
            try:
                return await respond(call, name, provider, provider_body, fallback=position > 0)
            except _RateLimited:
                log.warning("provider %s rate-limited for %s", name, call.request_id)
            except _WrongAnswer as exc:
                wrong_answer = exc
                log.warning("provider %s gave no valid JSON for %s: %s", name, call.request_id, exc)
            except PROVIDER_ERRORS as exc:
                if not (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in REQUEST_REFUSED):
                    await breaker.record_failure()
                log.warning("provider %s failed for %s: %s", name, call.request_id, exc)
        if wrong_answer:
            return self._refuse(call, 502, "invalid_answer", f"No provider gave an answer that matches the schema. {wrong_answer}")
        return self._refuse(call, 502, "all_providers_failed", "Every candidate provider failed or is unavailable.")

    # Answers

    def _cached_response(self, call: Call, answer: dict) -> JSONResponse | StreamingResponse:
        log.info("cache hit for %s (stream=%s)", call.request_id, call.req["stream"])
        self._trace(call, provider=CACHE_PROVIDER, answer=answer, cache_hit=True)
        return _whole_response(call, answer, {HEADER_CACHE: "hit", HEADER_PROVIDER: CACHE_PROVIDER})

    async def _json_response(
        self, call: Call, name: str, provider: OpenAIProvider, body: dict, *, fallback: bool,
    ) -> JSONResponse | StreamingResponse:
        answer = await self._with_429_retry(name, call, lambda: provider.chat(body))
        await self._router.breakers[name].record_success()

        if self._guardrails_enabled:
            _redact_response(answer)
            if _is_harmful(answer):
                log.warning("output guardrail triggered for %s", call.request_id)
                _replace_content(answer, OUTPUT_REFUSAL)
        if call.req["json_schema"]:
            answer = await self._repair_json(call, provider, body, answer)
        _enforce_max_tokens(answer, call.req.get("max_tokens"))

        self._save_to_cache(call, answer)
        self._trace(call, provider=name, answer=answer, fallback=fallback)
        return _whole_response(call, answer, {HEADER_CACHE: "miss", HEADER_PROVIDER: name})

    async def _stream_response(
        self, call: Call, name: str, provider: OpenAIProvider, body: dict, *, fallback: bool,
    ) -> StreamingResponse:
        # Nothing is sent to the client before the first chunk, so until then another provider can take over.
        first, rest = await self._with_429_retry(name, call, lambda: _open_stream(provider, body))
        return StreamingResponse(
            self._relay(call, name, first, rest, fallback=fallback),
            media_type=sse.MEDIA_TYPE,
            headers={HEADER_CACHE: "miss", HEADER_PROVIDER: name, "X-Accel-Buffering": "no"},
        )

    async def _relay(
        self, call: Call, name: str, first: bytes, rest: AsyncIterator[bytes], *, fallback: bool,
    ) -> AsyncIterator[bytes]:
        chunks: list[bytes] = []  # as the provider sent them
        guard = StreamGuard()
        complete, status = False, 200
        try:
            async for chunk in _chain(first, rest):
                chunks.append(chunk)
                if self._guardrails_enabled:
                    chunk = guard.push(chunk)
                    if guard.harmful:
                        log.warning("output guardrail stopped the stream of %s", call.request_id)
                        chunks[-1] = _stream_refusal(call, chunks)
                        yield chunks[-1]
                        break
                yield chunk
            else:
                complete = True
        except PROVIDER_ERRORS as exc:
            status = 500
            log.warning("stream from %s broke: %s", name, exc)
            yield guard.rest() + STREAM_BROKE
        finally:
            # Also reached when the client goes away, where complete is still False: half an answer is not cached.
            answer = sse.collect(chunks, call.req["model"])
            if self._guardrails_enabled:
                _redact_response(answer)
                complete = complete and not _is_harmful(answer)
            if complete:
                self._save_to_cache(call, answer)
            self._trace(call, provider=name, answer=answer, status=status, fallback=fallback)
            self._run(self._after_stream(name, rest, failed=status != 200))

    async def _after_stream(self, name: str, stream: AsyncIterator[bytes], *, failed: bool) -> None:
        with contextlib.suppress(Exception):
            await stream.aclose()
        breaker = self._router.breakers[name]
        await (breaker.record_failure() if failed else breaker.record_success())

    def _refuse(self, call: Call, status: int, code: str, message: str) -> JSONResponse:
        self._trace(call, status=status, error_code=code)
        return JSONResponse({"error": {"message": message, "type": "error", "code": code}}, status_code=status)

    # Steps

    async def _with_429_retry(self, name: str, call: Call, send: Callable[[], Awaitable[T]]) -> T:
        """Call the provider, waiting out up to RETRY_429_MAX 429s if the wait is short."""
        for attempt in itertools.count(1):
            try:
                return await send()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429:
                    raise
                await self._router.breakers[name].record_rate_limit()
                wait = _parse_retry_after(exc.response.headers.get("Retry-After"))
                if attempt > RETRY_429_MAX or wait > RETRY_429_MAX_WAIT:
                    raise _RateLimited from exc
                log.info("provider %s returned 429, waiting %.1fs for %s", name, wait, call.request_id)
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def _repair_json(self, call: Call, provider: OpenAIProvider, body: dict, answer: dict) -> dict:
        """Ask once more when the answer does not match the JSON schema."""
        schema = call.req["json_schema"]
        errors = _schema_errors(answer, schema)
        if not errors or answer["choices"][0].get("finish_reason") == CUT_OFF:
            return answer
        log.info("json validation failed for %s, attempting repair: %s", call.request_id, errors[:3])
        messages = build_repair_messages(call.req["messages"], _first_content(answer), errors, schema)
        try:
            repaired = await provider.chat({**body, "messages": messages})
        except PROVIDER_ERRORS as exc:
            log.warning("repair retry failed for %s: %s", call.request_id, exc)
            raise _WrongAnswer("; ".join(errors[:3])) from exc
        if self._guardrails_enabled:
            _redact_response(repaired)
        if errors := _schema_errors(repaired, schema):
            raise _WrongAnswer("; ".join(errors[:3]))
        return repaired

    async def _blocked_topics(self, tenant_id: int) -> list[str] | None:
        try:
            raw = await self._rdb.hget(f"tenant:{tenant_id}", "blocked_topics")
            return orjson.loads(raw) if raw else None
        except Exception:
            log.exception("could not read the blocked topics of tenant %s", tenant_id)
            return None

    # After the response

    def _run(self, work: Any) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _save_to_cache(self, call: Call, answer: dict) -> None:
        if call.cache_key and not (call.req["json_schema"] and _schema_errors(answer, call.req["json_schema"])):
            self._run(self._cache.put(call.cache_key, answer, call.tenant_id))

    def _trace(
        self, call: Call, *, provider: str = "", answer: dict | None = None, status: int = 200,
        error_code: str = "", cache_hit: bool = False, fallback: bool = False,
    ) -> None:
        answer = answer or {}
        usage = answer.get("usage") or {}
        self._run(trace.emit(self._rdb, {
            "request_id": call.request_id, "trace_id": call.trace_id, "tenant_id": call.tenant_id,
            "ts": time.time(), "provider": provider, "model": answer.get("model") or call.req["model"],
            "policy": call.policy, "status": status, "error_code": error_code,
            "latency_ms": (time.monotonic() - call.started) * 1000,
            "prompt_tokens": usage.get("prompt_tokens", 0), "completion_tokens": usage.get("completion_tokens", 0),
            "stream": bool(call.req["stream"]), "cache_hit": cache_hit, "fallback": fallback,
            "prompt_preview": _prompt_preview(call.req["messages"]),
            "response_preview": (_first_content(answer) or "")[:TRACE_PREVIEW_CHARS],
            "experiment_id": call.experiment_id, "variant": call.variant,
        }))


def _whole_response(call: Call, answer: dict, headers: dict[str, str]) -> JSONResponse | StreamingResponse:
    """A finished answer, in the form that was asked for."""
    if call.req["stream"]:
        return StreamingResponse(iter(sse.replay(answer)), media_type=sse.MEDIA_TYPE, headers=headers)
    return JSONResponse(answer, headers=headers)


def _is_harmful(answer: dict) -> bool:
    content = _first_content(answer)
    return bool(content) and guardrails.check_output(content) is not None


def _stream_refusal(call: Call, chunks: list[bytes]) -> bytes:
    """Ends a stream that was cut off. The provider's usage never came, so it is counted here and charged."""
    model = call.req["model"]
    usage = sse.collect(chunks, model)["usage"]
    usage["prompt_tokens"] = usage.get("prompt_tokens") or count_messages(call.req["messages"], model)
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    delta = {"content": f"\n\n[{OUTPUT_REFUSAL}]"}
    return sse.encode(
        {"model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": "content_filter"}]},
        {"model": model, "choices": [], "usage": usage},
    )


async def _open_stream(provider: OpenAIProvider, body: dict) -> tuple[bytes, AsyncIterator[bytes]]:
    """Wait for the first chunk, which is when a provider's error shows."""
    stream = provider.chat_stream(body)
    try:
        return await anext(stream), stream
    except StopAsyncIteration:
        raise httpx.RemoteProtocolError("the stream was empty") from None


async def _chain(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for chunk in rest:
        yield chunk


def _parse_retry_after(header: str | None) -> float:
    try:
        return float(header or RETRY_429_DEFAULT_WAIT)
    except ValueError:
        return RETRY_429_DEFAULT_WAIT


def _parse_chaos(header: str) -> str | None:
    for part in map(str.strip, header.split(",")):
        if part.startswith(CHAOS_PREFIX):
            return part.removeprefix(CHAOS_PREFIX).strip()
    return None


def _first_content(answer: dict) -> str | None:
    choices = answer.get("choices") or [{}]
    return choices[0].get("message", {}).get("content")


def _schema_errors(answer: dict, schema: dict) -> list[str]:
    content = _first_content(answer)
    return [] if content is None else validate_json_output(content, schema)


def _redact_response(answer: dict) -> None:
    for choice in answer.get("choices", []):
        msg = choice.get("message", {})
        if isinstance(msg.get("content"), str):
            msg["content"] = guardrails.redact_pii(msg["content"])


def _replace_content(answer: dict, replacement: str) -> None:
    for choice in answer.get("choices", []):
        msg = choice.get("message", {})
        if "content" in msg:
            msg["content"] = replacement


def _enforce_max_tokens(answer: dict, max_tokens: int | None) -> None:
    """For providers that ignore the limit: the client gets, and pays for, no more than it asked for."""
    usage = answer.get("usage") or {}
    if not max_tokens or usage.get("completion_tokens", 0) <= max_tokens or not _first_content(answer):
        return
    _replace_content(answer, cut(_first_content(answer), answer.get("model") or "", max_tokens))
    usage["completion_tokens"] = max_tokens
    usage["total_tokens"] = usage.get("prompt_tokens", 0) + max_tokens
    for choice in answer.get("choices", []):
        choice["finish_reason"] = "length"


def _prompt_preview(messages: list[dict]) -> str:
    """The start of the last user message."""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            return guardrails.text_of(msg)[:TRACE_PREVIEW_CHARS]
    return ""
