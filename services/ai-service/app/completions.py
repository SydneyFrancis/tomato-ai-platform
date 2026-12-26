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
from fastapi.responses import ORJSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import guardrails, sse, trace
from .ab_router import assign_variant
from .cache import CacheKey, SemanticCache
from .config import (
    PLATFORM_TENANT, POLICY_DEFAULT, RETRY_429_DEFAULT_WAIT, RETRY_429_MAX, RETRY_429_MAX_WAIT, TRACE_PREVIEW_CHARS,
)
from .json_validator import build_repair_messages, validate_json_output
from .providers.openai_provider import OpenAIProvider
from .routing import Router
from .schemas import BudgetExceeded, build_provider_body, parse_chat_request
from .tokens import count_messages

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
OUTPUT_REFUSAL = "I'm unable to provide that information."


class _RateLimited(Exception):
    pass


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

    async def handle(self, request: Request) -> ORJSONResponse | StreamingResponse:
        started = time.monotonic()
        headers = request.headers
        request_id = headers.get("X-Request-Id", "")
        tenant_id = int(headers.get("X-Tomato-Tenant", PLATFORM_TENANT))
        budget_header = headers.get("X-Tomato-Budget-Remaining-Tokens", "")
        budget_remaining = int(budget_header) if budget_header.isdigit() else None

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
        if blocked:
            return self._refuse(call, 400, "blocked_topic", "Request blocked by content policy.")

        if budget_remaining is not None:
            budget_remaining -= count_messages(req["messages"], req["model"])
            if budget_remaining <= 0:
                return self._refuse(call, 429, "budget_tokens", "Input tokens exceed remaining team budget.")
        try:
            provider_body = build_provider_body(req, budget_remaining, headers.get("X-Tomato-Budget-Policy", "soft"))
        except BudgetExceeded as exc:
            return self._refuse(call, 429, "budget_tokens", str(exc))

        if call.cache_key and (answer := await self._cache.get(call.cache_key, tenant_id)):
            return self._cached_response(call, answer)

        chaos_fail = _parse_chaos(headers.get("X-Tomato-Chaos", ""))
        respond = self._stream_response if req["stream"] else self._json_response
        for position, (name, provider) in enumerate(self._router.ordered_providers(req["model"], call.policy)):
            if name == chaos_fail or not await self._router.may_call(name):
                continue
            breaker = self._router.breakers[name]
            try:
                return await respond(call, name, provider, provider_body, fallback=position > 0)
            except _RateLimited:
                log.warning("provider %s rate-limited for %s after retry", name, request_id)
            except PROVIDER_ERRORS as exc:
                if not (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in REQUEST_REFUSED):
                    await breaker.record_failure()
                log.warning("provider %s failed for %s: %s", name, request_id, exc)
        return self._refuse(call, 502, "all_providers_failed", "Every candidate provider failed or is unavailable.")

    # Answers

    def _cached_response(self, call: Call, answer: dict) -> ORJSONResponse | StreamingResponse:
        log.info("cache hit for %s (stream=%s)", call.request_id, call.req["stream"])
        self._trace(call, provider=CACHE_PROVIDER, answer=answer, cache_hit=True)
        headers = {HEADER_CACHE: "hit", HEADER_PROVIDER: CACHE_PROVIDER}
        if call.req["stream"]:
            return StreamingResponse(iter(sse.replay(answer)), media_type=sse.MEDIA_TYPE, headers=headers)
        return ORJSONResponse(answer, headers=headers)

    async def _json_response(
        self, call: Call, name: str, provider: OpenAIProvider, body: dict, *, fallback: bool,
    ) -> ORJSONResponse:
        answer = await self._with_429_retry(name, call, lambda: provider.chat(body))
        await self._router.breakers[name].record_success()

        if self._guardrails_enabled:
            _redact_response(answer)
            content = _first_content(answer)
            if content and guardrails.check_output(content):
                log.warning("output guardrail triggered for %s", call.request_id)
                _replace_content(answer, OUTPUT_REFUSAL)
        if call.req["json_schema"]:
            answer = await self._repair_json(call, provider, body, answer)
        _enforce_max_tokens(answer, call.req.get("max_tokens"))

        self._save_to_cache(call, answer)
        self._trace(call, provider=name, answer=answer, fallback=fallback)
        return ORJSONResponse(answer, headers={HEADER_CACHE: "miss", HEADER_PROVIDER: name})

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
        chunks = [first]
        complete, status, blocked = False, 200, False
        check_interval = 10
        try:
            yield first
            async for chunk in rest:
                chunks.append(chunk)
                if self._guardrails_enabled and len(chunks) % check_interval == 0:
                    partial = sse.collect(chunks, call.req["model"])
                    content = _first_content(partial)
                    if content and guardrails.check_output(content):
                        log.warning("mid-stream guardrail triggered for %s at chunk %d", call.request_id, len(chunks))
                        blocked = True
                        yield _sse_refusal_chunk()
                        break
                yield chunk
            complete = not blocked
        except PROVIDER_ERRORS as exc:
            status = 500
            log.warning("stream from %s broke: %s", name, exc)
        finally:
            answer = sse.collect(chunks, call.req["model"])
            if self._guardrails_enabled:
                _redact_response(answer)
                content = _first_content(answer)
                if content and guardrails.check_output(content):
                    log.warning("output guardrail triggered on stream for %s", call.request_id)
            if complete:
                self._save_to_cache(call, answer)
            self._trace(call, provider=name, answer=answer, status=status, fallback=fallback)
            self._run(self._after_stream(name, rest, failed=status != 200))

    async def _after_stream(self, name: str, stream: AsyncIterator[bytes], *, failed: bool) -> None:
        with contextlib.suppress(Exception):
            await stream.aclose()
        breaker = self._router.breakers[name]
        await (breaker.record_failure() if failed else breaker.record_success())

    def _refuse(self, call: Call, status: int, code: str, message: str) -> ORJSONResponse:
        self._trace(call, status=status, error_code=code)
        return ORJSONResponse({"error": {"message": message, "type": "error", "code": code}}, status_code=status)

    # Steps

    async def _with_429_retry(self, name: str, call: Call, send: Callable[[], Awaitable[T]]) -> T:
        """Call the provider, waiting out up to RETRY_429_MAX 429s."""
        for attempt in itertools.count(1):
            try:
                return await send()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429:
                    raise
                await self._router.breakers[name].record_rate_limit()
                if attempt > RETRY_429_MAX:
                    raise _RateLimited from exc
                wait = _parse_retry_after(exc.response.headers.get("Retry-After"))
                log.info("provider %s returned 429, waiting %.1fs for %s", name, wait, call.request_id)
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def _repair_json(self, call: Call, provider: OpenAIProvider, body: dict, answer: dict) -> dict:
        """Ask once more when the answer does not match the JSON schema."""
        schema = call.req["json_schema"]
        errors = _schema_errors(answer, schema)
        if not errors:
            return answer
        log.info("json validation failed for %s, attempting repair: %s", call.request_id, errors[:3])
        messages = build_repair_messages(call.req["messages"], _first_content(answer), errors, schema)
        try:
            repaired = await provider.chat({**body, "messages": messages})
        except PROVIDER_ERRORS as exc:
            log.warning("repair retry failed for %s: %s", call.request_id, exc)
            return answer
        if self._guardrails_enabled:
            _redact_response(repaired)
        if errors := _schema_errors(repaired, schema):
            log.warning("repair retry also failed validation for %s: %s", call.request_id, errors[:3])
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


def _sse_refusal_chunk() -> bytes:
    import json as _json
    event = {"choices": [{"delta": {"content": f"\n\n[{OUTPUT_REFUSAL}]"}, "finish_reason": "content_filter"}]}
    return f"data: {_json.dumps(event)}\n\ndata: [DONE]\n\n".encode()


async def _open_stream(provider: OpenAIProvider, body: dict) -> tuple[bytes, AsyncIterator[bytes]]:
    """Wait for the first chunk, which is when a provider's error shows."""
    stream = provider.chat_stream(body)
    try:
        return await anext(stream), stream
    except StopAsyncIteration:
        raise httpx.RemoteProtocolError("the stream was empty") from None


def _parse_retry_after(header: str | None) -> float:
    try:
        return min(float(header or RETRY_429_DEFAULT_WAIT), RETRY_429_MAX_WAIT)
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
    if not max_tokens:
        return
    usage = answer.get("usage") or {}
    if usage.get("completion_tokens", 0) > max_tokens:
        content = _first_content(answer)
        if content:
            words = content.split()
            trimmed = []
            tokens = 0
            for word in words:
                tokens += (len(word) + 3) // 4
                if tokens > max_tokens:
                    break
                trimmed.append(word)
            _replace_content(answer, " ".join(trimmed))
            usage["completion_tokens"] = max_tokens
            usage["total_tokens"] = usage.get("prompt_tokens", 0) + max_tokens
            for choice in answer.get("choices", []):
                choice["finish_reason"] = "length"


def _prompt_preview(messages: list[dict]) -> str:
    """The start of the last user message that is plain text."""
    for msg in reversed(messages):
        content = msg.get("content", "")
        if msg.get("role") == "user" and isinstance(content, str):
            return content[:TRACE_PREVIEW_CHARS]
    return ""
