from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text as sa_text

import asyncio

from . import otel_exporter
from .cache import SemanticCache
from .completions import handle_completions
from . import trace as trace_mod
from .config import PROVIDER_GEMINI, PROVIDER_GROQ, PROVIDER_LLAMACPP, PROVIDER_OLLAMA, PROVIDER_OPENAI, Settings
from .health_checker import HealthChecker
from .database import create_engine, create_session_factory
from .providers.gemini_provider import GeminiProvider
from .providers.mock_provider import MockProvider
from .providers.ollama_provider import OllamaProvider
from .providers.openai_provider import OpenAIProvider
from .providers.rate_limiter import ProviderRateLimiter
from .routing import Router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("ai-service")

settings = Settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    rdb = aioredis.from_url(settings.redis_url, decode_responses=True, max_connections=200)
    log.info("connected to redis")

    db_engine = create_engine(settings.database_url)
    db_sf = create_session_factory(db_engine)
    log.info("connected to postgres (tomato_ai, read/write/delete)")

    providers = {}
    if settings.openai_api_key:
        providers[PROVIDER_OPENAI] = OpenAIProvider(settings.openai_api_key, settings.openai_base_url)
        log.info("openai provider configured")
    if settings.gemini_api_key:
        providers[PROVIDER_GEMINI] = GeminiProvider(settings.gemini_api_key, settings.gemini_base_url)
        log.info("gemini provider configured")
    if settings.groq_api_key:
        providers[PROVIDER_GROQ] = OpenAIProvider(settings.groq_api_key, settings.groq_base_url)
        log.info("groq provider configured")
    if settings.llamacpp_base_url:
        providers[PROVIDER_LLAMACPP] = OpenAIProvider("llamacpp", settings.llamacpp_base_url)
        log.info("llamacpp provider configured at %s", settings.llamacpp_base_url)
    if settings.ollama_base_url:
        providers[PROVIDER_OLLAMA] = OllamaProvider(settings.ollama_base_url, settings.ollama_model)
        log.info("ollama provider configured at %s (model=%s)", settings.ollama_base_url, settings.ollama_model)
    if settings.mock_provider_url:
        providers["mock"] = MockProvider(settings.mock_provider_url)
        log.info("mock provider configured at %s", settings.mock_provider_url)

    if not providers:
        log.warning("no providers configured, using mock only")
        providers["mock"] = MockProvider("http://mock-provider:9000")

    rpm_limits = {
        PROVIDER_OPENAI: settings.openai_rpm_limit,
        PROVIDER_GEMINI: settings.gemini_rpm_limit,
        PROVIDER_GROQ: settings.groq_rpm_limit,
        PROVIDER_LLAMACPP: settings.llamacpp_rpm_limit,
        PROVIDER_OLLAMA: settings.ollama_rpm_limit,
    }
    rate_limiter = ProviderRateLimiter(rdb, rpm_limits)

    health_checker = None
    if settings.health_check_enabled:
        health_checker = HealthChecker(providers, interval=settings.health_check_interval_seconds)

    default = settings.default_provider if settings.default_provider in providers else next(iter(providers))
    router = Router(providers, default, rate_limiter=rate_limiter, health_checker=health_checker)

    cache = None
    if settings.cache_enabled:
        cache = SemanticCache(
            db_sf,
            threshold=settings.cache_similarity_threshold,
        )
        log.info("semantic cache enabled (threshold=%.2f, pgvector)", settings.cache_similarity_threshold)

    if settings.otel_enabled:
        otel_exporter.init(settings.otel_endpoint)

    if health_checker:
        health_checker.start()

    rdb_consumer = aioredis.from_url(settings.redis_url, decode_responses=False, max_connections=10)
    consumer_task = asyncio.create_task(trace_mod.run_consumer(rdb_consumer, db_sf))

    app.state.redis = rdb
    app.state.router = router
    app.state.cache = cache
    app.state.db = db_sf

    yield

    consumer_task.cancel()
    try:
        await consumer_task
    except asyncio.CancelledError:
        pass
    await rdb_consumer.aclose()
    if health_checker:
        await health_checker.stop()
    for p in router._providers.values():
        await p.close()
    await db_engine.dispose()
    await rdb.aclose()


app = FastAPI(title="Tomato AI Service", lifespan=lifespan, docs_url="/docs" if settings.test_hooks else None)


async def _check_internal_token(request: Request):
    if settings.internal_token:
        token = request.headers.get("X-Tomato-Internal-Token", "")
        if token != settings.internal_token:
            return JSONResponse(
                {"error": {"message": "Invalid internal token", "type": "auth", "code": "unauthorized"}},
                status_code=401,
            )
    return None


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    denied = await _check_internal_token(request)
    if denied:
        return denied
    return await handle_completions(
        request, request.app.state.router, request.app.state.cache,
        request.app.state.redis, request.app.state.db, settings.guardrails_enabled,
    )


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ai-service"}


@app.get("/health/providers")
async def provider_health(request: Request):
    denied = await _check_internal_token(request)
    if denied:
        return denied
    router = request.app.state.router
    return {
        "providers": router.health_states(),
        "breakers": router.breaker_states(),
    }


@app.get("/cache/metrics")
async def cache_metrics(request: Request):
    denied = await _check_internal_token(request)
    if denied:
        return denied
    cache = request.app.state.cache
    if cache is None:
        return {"enabled": False}
    metrics = await cache.get_metrics()
    metrics["enabled"] = True
    metrics["threshold"] = settings.cache_similarity_threshold
    return metrics


@app.get("/traces")
async def list_traces(
    request: Request,
    tenant_id: int = Query(0),
    limit: int = Query(50, ge=1, le=200),
    trace_id: str | None = Query(None),
):
    denied = await _check_internal_token(request)
    if denied:
        return denied
    db = request.app.state.db
    async with db() as session:
        await session.execute(
            sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
        where = "WHERE 1=1"
        params: dict = {"lim": limit}
        if trace_id:
            where += " AND trace_id = :trc"
            params["trc"] = trace_id
        rows = await session.execute(
            sa_text(
                "SELECT request_id, trace_id, tenant_id, source, provider, model, status, "
                "latency_ms, prompt_tokens, completion_tokens, created_at "
                f"FROM request_traces {where} ORDER BY created_at DESC LIMIT :lim"
            ),
            params,
        )
        return {
            "traces": [dict(r._mapping) for r in rows],
            "count": rows.rowcount,
        }


@app.delete("/traces")
async def delete_old_traces(
    request: Request,
    tenant_id: int = Query(...),
    older_than_hours: int = Query(24),
):
    denied = await _check_internal_token(request)
    if denied:
        return denied
    db = request.app.state.db
    async with db() as session:
        await session.execute(
            sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
        result = await session.execute(
            sa_text(
                "DELETE FROM request_traces "
                "WHERE tenant_id = :tid AND created_at < now() - make_interval(hours => :hours) "
                "RETURNING request_id"
            ),
            {"tid": tenant_id, "hours": older_than_hours},
        )
        deleted = [r[0] for r in result]
        await session.commit()
        return {"deleted_count": len(deleted), "tenant_id": tenant_id}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=settings.listen_port)
