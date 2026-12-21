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

from . import guardrails, trace
from .cache import SemanticCache
from .routing import Router
from .schemas import build_provider_body, cache_key, parse_chat_request

log = logging.getLogger(__name__)

HEADER_CACHE = "X-Tomato-Cache"
HEADER_PROVIDER = "X-Tomato-Provider"


async def handle_completions(
    request: Request,
    router: Router,
    cache: SemanticCache | None,
    redis_conn: Any,
    guardrails_enabled: bool,
) -> JSONResponse | StreamingResponse:
    request_id = request.headers.get("X-Request-Id", "")
    team_id = request.headers.get("X-Tomato-Team", "")
    chaos = request.headers.get("X-Tomato-Chaos", "")
    budget_str = request.headers.get("X-Tomato-Budget-Remaining-Tokens", "")
    budget_remaining = int(budget_str) if budget_str.isdigit() else None
    chaos_fail = _parse_chaos(chaos)

    raw = await request.body()
    body = _loads(raw)
    req = parse_chat_request(body)
    req["model"] = router.resolve_model(req["model"])

    if guardrails_enabled:
        blocked = guardrails.check_blocked(req["messages"])
        if blocked:
            return _error(400, "blocked_topic", "Request blocked by content policy.")
        req["messages"] = guardrails.redact_messages(req["messages"])

    if cache and not req["stream"]:
        key = cache_key(req["model"], req["messages"])
        cached = await cache.get(key)
        if cached:
            log.info("cache hit for %s", request_id)
            return JSONResponse(cached, headers={HEADER_CACHE: "hit", HEADER_PROVIDER: "cache"})

    provider_body = build_provider_body(req, budget_remaining)
    candidates = router.ordered_providers(req["model"], chaos_fail)
    if not candidates:
        return _error(502, "all_providers_failed", "No available providers.")

    if req["stream"]:
        return await _stream_response(
            candidates, provider_body, router, request_id, team_id, redis_conn
        )
    return await _json_response(
        candidates, provider_body, router, cache, req, request_id, team_id,
        redis_conn, guardrails_enabled,
    )


async def _json_response(
    candidates: list,
    provider_body: dict,
    router: Router,
    cache: SemanticCache | None,
    req: dict,
    request_id: str,
    team_id: str,
    redis_conn: Any,
    guardrails_enabled: bool,
) -> JSONResponse:
    last_err = None
    for name, provider in candidates:
        try:
            start = time.monotonic()
            result = await provider.chat(provider_body)
            elapsed = (time.monotonic() - start) * 1000
            router.record_success(name)
            log.info("provider %s responded in %.0fms for %s", name, elapsed, request_id)

            if guardrails_enabled:
                _redact_response(result)

            if cache:
                key = cache_key(req["model"], req["messages"])
                asyncio.ensure_future(cache.put(key, result))

            trace.emit_bg(redis_conn, {
                "request_id": request_id, "team_id": team_id,
                "provider": name, "model": result.get("model", req["model"]),
                "status": 200, "latency_ms": elapsed,
                "prompt_tokens": _usage(result, "prompt_tokens"),
                "completion_tokens": _usage(result, "completion_tokens"),
            })
            return JSONResponse(result, headers={HEADER_PROVIDER: name})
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
    request_id: str,
    team_id: str,
    redis_conn: Any,
) -> StreamingResponse:
    last_err = None
    for name, provider in candidates:
        try:
            stream = provider.chat_stream(provider_body)

            async def _relay(s=stream, pname=name):
                try:
                    async for chunk in s:
                        yield chunk
                    router.record_success(pname)
                except Exception as exc:
                    router.record_failure(pname)
                    log.warning("stream from %s broke: %s", pname, exc)

            return StreamingResponse(
                _relay(),
                media_type="text/event-stream",
                headers={HEADER_PROVIDER: name, "X-Accel-Buffering": "no"},
            )
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            router.record_failure(name)
            last_err = exc
            log.warning("provider %s stream failed for %s: %s", name, request_id, exc)
            continue

    log.error("all providers stream failed for %s: %s", request_id, last_err)
    return _error(502, "all_providers_failed", "Every candidate provider failed.")


def _redact_response(result: dict) -> None:
    for choice in result.get("choices", []):
        msg = choice.get("message", {})
        content = msg.get("content")
        if isinstance(content, str):
            msg["content"] = guardrails.redact_pii(content)


def _parse_chaos(header: str) -> str | None:
    if not header:
        return None
    for part in header.split(","):
        part = part.strip()
        if part.startswith("fail-provider="):
            return part.split("=", 1)[1].strip()
    return None


def _usage(result: dict, key: str) -> int:
    return result.get("usage", {}).get(key, 0)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": "error", "code": code}},
        status_code=status,
    )
