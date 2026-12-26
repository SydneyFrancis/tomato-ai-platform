from __future__ import annotations

import logging
import time
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import StreamingResponse

try:
    from fastapi.responses import ORJSONResponse as JSONResponse
except ImportError:
    from fastapi.responses import JSONResponse

try:
    import orjson
    _loads = orjson.loads
except ImportError:
    import json
    _loads = json.loads

import asyncio

from sqlalchemy import text as sa_text

from . import guardrails, trace
from .cache import SemanticCache
from .config import PLATFORM_TENANT, RETRY_429_DEFAULT_WAIT, RETRY_429_MAX, RETRY_429_MAX_WAIT, TRACE_PREVIEW_CHARS
from .json_validator import build_repair_messages, validate_json_output
from .routing import Router
from .schemas import BudgetExceeded, build_provider_body, parse_chat_request
from .tokens import count_messages

log = logging.getLogger(__name__)

HEADER_CACHE = "X-Tomato-Cache"
HEADER_PROVIDER = "X-Tomato-Provider"


class _RateLimited(Exception):
    pass


def _parse_retry_after(header: str | None) -> float:
    if not header:
        return RETRY_429_DEFAULT_WAIT
    try:
        return min(float(header), RETRY_429_MAX_WAIT)
    except (ValueError, TypeError):
        return RETRY_429_DEFAULT_WAIT


async def _call_with_retry(
    provider, body: dict, name: str, router: Router, request_id: str,
) -> tuple[dict, float]:
    total_elapsed = 0.0
    for attempt in range(1 + RETRY_429_MAX):
        start = time.monotonic()
        try:
            result = await provider.chat(body)
            total_elapsed += (time.monotonic() - start) * 1000
            return result, total_elapsed
        except httpx.HTTPStatusError as exc:
            total_elapsed += (time.monotonic() - start) * 1000
            if exc.response.status_code != 429:
                raise
            router.record_rate_limit(name)
            if attempt >= RETRY_429_MAX:
                log.warning("provider %s 429 after %d retries for %s", name, attempt + 1, request_id)
                raise _RateLimited() from exc
            retry_after = exc.response.headers.get("Retry-After")
            wait = _parse_retry_after(retry_after)
            log.info("provider %s returned 429, waiting %.1fs for %s", name, wait, request_id)
            await asyncio.sleep(wait)
    raise _RateLimited()


async def handle_completions(
    request: Request,
    router: Router,
    cache: SemanticCache | None,
    redis_conn: Any,
    db_sf: Any,
    guardrails_enabled: bool,
) -> JSONResponse | StreamingResponse:
    request_id = request.headers.get("X-Request-Id", "")
    trace_id = request.headers.get("X-Tomato-Trace-Id", "")
    tenant_id = int(request.headers.get("X-Tomato-Tenant", PLATFORM_TENANT))
    chaos = request.headers.get("X-Tomato-Chaos", "")
    routing_policy = request.headers.get("X-Tomato-Routing-Policy", "default")
    budget_str = request.headers.get("X-Tomato-Budget-Remaining-Tokens", "")
    budget_remaining = int(budget_str) if budget_str.isdigit() else None
    budget_policy = request.headers.get("X-Tomato-Budget-Policy", "soft")
    chaos_fail = _parse_chaos(chaos)

    raw = await request.body()
    body = _loads(raw)
    req = parse_chat_request(body)
    req["model"] = router.resolve_model(req["model"])

    from .ab_router import assign_variant
    experiment_id, variant, ab_overrides = await assign_variant(db_sf, tenant_id, request_id)
    if ab_overrides.get("model"):
        req["model"] = router.resolve_model(ab_overrides["model"])
    if ab_overrides.get("routing_policy"):
        routing_policy = ab_overrides["routing_policy"]

    if guardrails_enabled:
        team_topics = await _get_blocked_topics(redis_conn, tenant_id)
        blocked = guardrails.check_blocked(req["messages"], team_topics)
        if blocked:
            return _error(400, "blocked_topic", "Request blocked by content policy.")
        req["messages"] = guardrails.redact_messages(req["messages"])

    input_tokens = count_messages(req["messages"], req["model"])
    if budget_remaining is not None and input_tokens >= budget_remaining:
        return _error(429, "budget_tokens", "Input tokens exceed remaining team budget.")
    if budget_remaining is not None:
        budget_remaining = budget_remaining - input_tokens

    if cache:
        cached = await cache.get(req["model"], req["messages"], tenant_id)
        if cached:
            log.info("cache hit for %s (stream=%s)", request_id, req["stream"])
            return JSONResponse(cached, headers={HEADER_CACHE: "hit", HEADER_PROVIDER: "cache"})

    try:
        provider_body = build_provider_body(req, budget_remaining, budget_policy)
    except BudgetExceeded as exc:
        return _error(429, "budget_tokens", str(exc))
    candidates = await router.ordered_providers(req["model"], chaos_fail, routing_policy)
    if not candidates:
        return _error(502, "all_providers_failed", "No available providers.")

    if req["stream"]:
        return await _stream_response(
            candidates, provider_body, router, cache, req, request_id, trace_id,
            tenant_id, redis_conn, db_sf, experiment_id, variant,
        )
    return await _json_response(
        candidates, provider_body, router, cache, req, request_id, trace_id,
        tenant_id, redis_conn, db_sf, guardrails_enabled, experiment_id, variant,
    )


async def _json_response(
    candidates: list,
    provider_body: dict,
    router: Router,
    cache: SemanticCache | None,
    req: dict,
    request_id: str,
    trace_id: str,
    tenant_id: int,
    redis_conn: Any,
    db_sf: Any,
    guardrails_enabled: bool,
    experiment_id: str | None = None,
    variant: str | None = None,
) -> JSONResponse:
    json_schema = req.get("json_schema")
    last_err = None
    for name, provider in candidates:
        try:
            result, elapsed = await _call_with_retry(provider, provider_body, name, router, request_id)
            router.record_success(name)
            log.info("provider %s responded in %.0fms for %s", name, elapsed, request_id)

            if guardrails_enabled:
                _redact_response(result)
                content_check = _first_content(result)
                if content_check and guardrails.check_output(content_check):
                    log.warning("output guardrail triggered for %s", request_id)
                    _replace_content(result, "I'm unable to provide that information.")

            if json_schema:
                content = _first_content(result)
                if content is not None:
                    errors = validate_json_output(content, json_schema)
                    if errors:
                        log.info("json validation failed for %s, attempting repair: %s", request_id, errors[:3])
                        repair_msgs = build_repair_messages(req["messages"], content, errors, json_schema)
                        repair_body = dict(provider_body, messages=repair_msgs)
                        try:
                            start2 = time.monotonic()
                            result = await provider.chat(repair_body)
                            elapsed += (time.monotonic() - start2) * 1000
                            if guardrails_enabled:
                                _redact_response(result)
                            content2 = _first_content(result)
                            if content2 is not None:
                                errors2 = validate_json_output(content2, json_schema)
                                if errors2:
                                    log.warning("repair retry also failed validation for %s: %s", request_id, errors2[:3])
                        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                            log.warning("repair retry failed for %s: %s", request_id, exc)

            if cache:
                asyncio.ensure_future(cache.put(req["model"], req["messages"], result, tenant_id))

            trace_event = {
                "request_id": request_id, "trace_id": trace_id,
                "tenant_id": tenant_id,
                "provider": name, "model": result.get("model", req["model"]),
                "status": 200, "latency_ms": elapsed,
                "prompt_tokens": _usage(result, "prompt_tokens"),
                "completion_tokens": _usage(result, "completion_tokens"),
                "prompt_preview": _prompt_preview(req["messages"]),
                "response_preview": _response_preview(result),
                "experiment_id": experiment_id, "variant": variant,
            }
            trace.emit_bg(redis_conn, trace_event)
            asyncio.ensure_future(_persist_trace(db_sf, trace_event))
            return JSONResponse(result, headers={HEADER_PROVIDER: name})
        except _RateLimited:
            router.record_rate_limit(name)
            log.warning("provider %s rate-limited for %s after retry", name, request_id)
            continue
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            router.record_failure(name)
            last_err = exc
            log.warning("provider %s failed for %s: %s", name, request_id, exc)
            continue

    log.error("all providers failed for %s: %s", request_id, last_err)
    return _error(502, "all_providers_failed", "Every candidate provider failed.")


async def _stream_response(
    candidates: list,
    provider_body: dict,
    router: Router,
    cache: SemanticCache | None,
    req: dict,
    request_id: str,
    trace_id: str,
    tenant_id: int,
    redis_conn: Any,
    db_sf: Any,
    experiment_id: str | None = None,
    variant: str | None = None,
) -> StreamingResponse:
    last_err = None
    for name, provider in candidates:
        try:
            stream = provider.chat_stream(provider_body)
            start = time.monotonic()

            async def _relay(s=stream, pname=name, t0=start):
                collected = []
                stream_status = 200
                try:
                    async for chunk in s:
                        collected.append(chunk)
                        yield chunk
                    router.record_success(pname)
                except Exception as exc:
                    stream_status = 500
                    router.record_failure(pname)
                    log.warning("stream from %s broke: %s", pname, exc)
                finally:
                    elapsed = (time.monotonic() - t0) * 1000
                    resp_text = _extract_stream_content(collected)
                    if cache and resp_text and stream_status == 200:
                        agg = {"choices": [{"message": {"role": "assistant", "content": resp_text}, "index": 0, "finish_reason": "stop"}], "model": req["model"]}
                        asyncio.ensure_future(cache.put(req["model"], req["messages"], agg, tenant_id))
                    trace_event = {
                        "request_id": request_id, "trace_id": trace_id,
                        "tenant_id": tenant_id,
                        "provider": pname, "model": req["model"],
                        "status": stream_status, "latency_ms": elapsed,
                        "prompt_tokens": 0, "completion_tokens": 0,
                        "prompt_preview": _prompt_preview(req["messages"]),
                        "response_preview": resp_text[:TRACE_PREVIEW_CHARS] if resp_text else "",
                        "experiment_id": experiment_id, "variant": variant,
                    }
                    trace.emit_bg(redis_conn, trace_event)
                    asyncio.ensure_future(_persist_trace(db_sf, trace_event))

            return StreamingResponse(
                _relay(),
                media_type="text/event-stream",
                headers={HEADER_PROVIDER: name, "X-Accel-Buffering": "no"},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                router.record_rate_limit(name)
                log.warning("provider %s stream rate-limited for %s", name, request_id)
            else:
                router.record_failure(name)
            last_err = exc
            log.warning("provider %s stream failed for %s: %s", name, request_id, exc)
            continue
        except httpx.RequestError as exc:
            router.record_failure(name)
            last_err = exc
            log.warning("provider %s stream failed for %s: %s", name, request_id, exc)
            continue

    log.error("all providers stream failed for %s: %s", request_id, last_err)
    return _error(502, "all_providers_failed", "Every candidate provider failed.")


def _first_content(result: dict) -> str | None:
    choices = result.get("choices", [])
    if choices:
        return choices[0].get("message", {}).get("content")
    return None


def _redact_response(result: dict) -> None:
    for choice in result.get("choices", []):
        msg = choice.get("message", {})
        content = msg.get("content")
        if isinstance(content, str):
            msg["content"] = guardrails.redact_pii(content)


def _replace_content(result: dict, replacement: str) -> None:
    for choice in result.get("choices", []):
        msg = choice.get("message", {})
        if "content" in msg:
            msg["content"] = replacement


async def _get_blocked_topics(redis_conn: Any, tenant_id: int) -> list[str] | None:
    if not redis_conn or tenant_id == PLATFORM_TENANT:
        return None
    try:
        raw = await redis_conn.hget(f"tenant:{tenant_id}", "blocked_topics")
        return _loads(raw) if raw else None
    except Exception:
        return None


def _parse_chaos(header: str) -> str | None:
    if not header:
        return None
    for part in header.split(","):
        part = part.strip()
        if part.startswith("fail-provider="):
            return part.split("=", 1)[1].strip()
    return None


def _prompt_preview(messages: list[dict]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                return content[:TRACE_PREVIEW_CHARS]
    return ""


def _response_preview(result: dict) -> str:
    content = _first_content(result)
    if content:
        return content[:TRACE_PREVIEW_CHARS]
    return ""


def _extract_stream_content(chunks: list[bytes]) -> str:
    parts = []
    for raw in chunks:
        line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
        for segment in line.split("\n"):
            if segment.startswith("data: ") and segment != "data: [DONE]":
                try:
                    obj = _loads(segment[6:])
                    delta = obj.get("choices", [{}])[0].get("delta", {})
                    c = delta.get("content", "")
                    if c:
                        parts.append(c)
                except Exception:
                    pass
    return "".join(parts)


async def _persist_trace(db_sf: Any, ev: dict) -> None:
    if db_sf is None:
        return
    try:
        async with db_sf() as session:
            await session.execute(
                sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
                {"tid": str(ev["tenant_id"])},
            )
            await session.execute(
                sa_text(
                    "INSERT INTO request_traces "
                    "(tenant_id, stream_id, request_id, trace_id, source, provider, model, "
                    "status, latency_ms, prompt_tokens, completion_tokens, "
                    "experiment_id, variant, created_at) "
                    "VALUES (:tid, :sid, :rid, :trc, 'ai-service', :provider, :model, "
                    ":status, :latency, :ptok, :ctok, :eid, :var, now()) "
                    "ON CONFLICT DO NOTHING"
                ),
                {
                    "tid": ev["tenant_id"],
                    "sid": f"{ev.get('request_id', '')}-{ev.get('provider', '')}",
                    "rid": ev.get("request_id", ""),
                    "trc": ev.get("trace_id", ""),
                    "provider": ev.get("provider"),
                    "model": ev.get("model"),
                    "status": ev.get("status", 200),
                    "latency": ev.get("latency_ms", 0),
                    "ptok": ev.get("prompt_tokens", 0),
                    "ctok": ev.get("completion_tokens", 0),
                    "eid": ev.get("experiment_id"),
                    "var": ev.get("variant"),
                },
            )
            await session.commit()
    except Exception as exc:
        log.debug("trace persist failed (non-critical): %s", exc)


def _usage(result: dict, key: str) -> int:
    return result.get("usage", {}).get(key, 0)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": "error", "code": code}},
        status_code=status,
    )
