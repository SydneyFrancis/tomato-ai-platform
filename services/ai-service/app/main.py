from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text as sa_text

from . import otel_exporter, trace
from .cache import SemanticCache
from .completions import CompletionService
from .config import (
    FALLBACK_MODELS, MODEL_PREFIXES, PROVIDER_GEMINI, PROVIDER_GROQ, PROVIDER_LLAMACPP, PROVIDER_MOCK,
    PROVIDER_OPENAI, TOOL_CALL_FIELDS, Settings,
)
from .database import create_engine, create_session_factory, tenant_session
from .health_checker import HealthChecker
from .providers.openai_provider import OpenAIProvider
from .routing import Router

DEFAULT_MOCK_URL = "http://mock-provider:9000"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("ai-service")

settings = Settings()


def _build_providers() -> dict[str, OpenAIProvider]:
    providers: dict[str, OpenAIProvider] = {}
    for name, url, api_key in (
        (PROVIDER_OPENAI, settings.openai_base_url, settings.openai_api_key),
        (PROVIDER_GEMINI, settings.gemini_base_url, settings.gemini_api_key),
        (PROVIDER_GROQ, settings.groq_base_url, settings.groq_api_key),
    ):
        if api_key:
            providers[name] = OpenAIProvider(
                url, api_key, MODEL_PREFIXES[name], FALLBACK_MODELS[name], TOOL_CALL_FIELDS.get(name),
            )
    if settings.llamacpp_base_url:
        providers[PROVIDER_LLAMACPP] = OpenAIProvider(settings.llamacpp_base_url, PROVIDER_LLAMACPP)
    if settings.mock_provider_url or not providers:
        mock_url = (settings.mock_provider_url or DEFAULT_MOCK_URL).rstrip("/")
        providers[PROVIDER_MOCK] = OpenAIProvider(f"{mock_url}/v1", PROVIDER_MOCK)
    log.info("providers configured: %s", ", ".join(providers))
    return providers


@asynccontextmanager
async def lifespan(app: FastAPI):
    rdb = aioredis.from_url(settings.redis_url, decode_responses=True, max_connections=200)
    db_engine = create_engine(settings.database_url)
    db = create_session_factory(db_engine)

    providers = _build_providers()
    rpm_limits = {
        PROVIDER_OPENAI: settings.openai_rpm_limit,
        PROVIDER_GEMINI: settings.gemini_rpm_limit,
        PROVIDER_GROQ: settings.groq_rpm_limit,
        PROVIDER_LLAMACPP: settings.llamacpp_rpm_limit,
    }
    health_checker = None
    if settings.health_check_enabled:
        health_checker = HealthChecker(providers, settings.health_check_interval_seconds)
        health_checker.start()
    default = settings.default_provider if settings.default_provider in providers else next(iter(providers))
    router = Router(providers, default, rdb, rpm_limits, health_checker)

    cache = None
    if settings.cache_enabled:
        cache = SemanticCache(db, rdb, settings.cache_similarity_threshold, settings.cache_ttl_seconds)
        log.info("semantic cache enabled (threshold=%.2f, pgvector)", settings.cache_similarity_threshold)
    if settings.otel_enabled:
        otel_exporter.init(settings.otel_endpoint)

    rdb_consumer = aioredis.from_url(settings.redis_url, decode_responses=False, max_connections=10)
    workers = [
        asyncio.create_task(trace.run_consumer(rdb_consumer, db)),
        asyncio.create_task(trace.run_clean_up(db, settings.trace_retention_days)),
    ]

    app.state.router = router
    app.state.cache = cache
    app.state.db = db
    app.state.completions = CompletionService(router, cache, rdb, db, settings.guardrails_enabled)

    yield

    for worker in workers:
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker
    await rdb_consumer.aclose()
    if health_checker:
        await health_checker.stop()
    for provider in providers.values():
        await provider.close()
    await db_engine.dispose()
    await rdb.aclose()


app = FastAPI(title="Tomato AI Service", lifespan=lifespan, docs_url="/docs" if settings.test_hooks else None)


class Unauthorized(Exception):
    pass


@app.exception_handler(Unauthorized)
async def _unauthorized(_request: Request, _exc: Unauthorized) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": "Invalid internal token", "type": "auth", "code": "unauthorized"}}, status_code=401,
    )


async def require_internal_token(request: Request) -> None:
    given = request.headers.get("X-Tomato-Internal-Token", "")
    if not secrets.compare_digest(given.encode(), settings.internal_token.encode()):
        raise Unauthorized


@app.post("/v1/chat/completions", dependencies=[Depends(require_internal_token)])
async def chat_completions(request: Request):
    return await request.app.state.completions.handle(request)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ai-service"}


@app.get("/health/providers", dependencies=[Depends(require_internal_token)])
async def provider_health(request: Request):
    router = request.app.state.router
    return {
        "providers": router.health_states(),
        "breakers": await router.breaker_states(),
    }


@app.get("/cache/metrics", dependencies=[Depends(require_internal_token)])
async def cache_metrics(request: Request):
    cache = request.app.state.cache
    if cache is None:
        return {"enabled": False}
    return {**await cache.get_metrics(), "enabled": True, "threshold": settings.cache_similarity_threshold}


@app.get("/traces", dependencies=[Depends(require_internal_token)])
async def list_traces(
    request: Request,
    tenant_id: int = Query(0),
    limit: int = Query(50, ge=1, le=200),
    trace_id: str | None = Query(None),
):
    async with tenant_session(request.app.state.db, tenant_id) as session:
        rows = await session.execute(
            sa_text(
                "SELECT request_id, trace_id, tenant_id, source, provider, model, status, "
                "latency_ms, prompt_tokens, completion_tokens, created_at "
                f"FROM request_traces {'WHERE trace_id = :trc ' if trace_id else ''}ORDER BY created_at DESC LIMIT :lim"
            ),
            {"lim": limit, **({"trc": trace_id} if trace_id else {})},
        )
        traces = [dict(r._mapping) for r in rows]
    return {"traces": traces, "count": len(traces)}


@app.delete("/traces", dependencies=[Depends(require_internal_token)])
async def delete_old_traces(
    request: Request,
    tenant_id: int = Query(...),
    older_than_hours: int = Query(24),
):
    async with tenant_session(request.app.state.db, tenant_id) as session:
        result = await session.execute(
            sa_text(
                "DELETE FROM request_traces "
                "WHERE tenant_id = :tid AND created_at < now() - make_interval(hours => :hours)"
            ),
            {"tid": tenant_id, "hours": older_than_hours},
        )
        await session.commit()
    return {"deleted_count": result.rowcount, "tenant_id": tenant_id}
