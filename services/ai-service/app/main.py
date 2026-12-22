from __future__ import annotations

import logging

import redis.asyncio as aioredis
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .cache import SemanticCache
from .completions import handle_completions
from .config import PROVIDER_GEMINI, PROVIDER_OPENAI, Settings
from .providers.gemini_provider import GeminiProvider
from .providers.mock_provider import MockProvider
from .providers.openai_provider import OpenAIProvider
from .routing import Router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("ai-service")

settings = Settings()
app = FastAPI(title="Tomato AI Service", docs_url="/docs" if settings.test_hooks else None)

_redis: aioredis.Redis | None = None
_router: Router | None = None
_cache: SemanticCache | None = None


@app.on_event("startup")
async def _startup() -> None:
    global _redis, _router, _cache

    _redis = aioredis.from_url(settings.redis_url, decode_responses=True, max_connections=200)
    log.info("connected to redis")

    providers = {}
    if settings.openai_api_key:
        providers[PROVIDER_OPENAI] = OpenAIProvider(settings.openai_api_key, settings.openai_base_url)
        log.info("openai provider configured")
    if settings.gemini_api_key:
        providers[PROVIDER_GEMINI] = GeminiProvider(settings.gemini_api_key, settings.gemini_base_url)
        log.info("gemini provider configured")
    if settings.mock_provider_url:
        providers["mock"] = MockProvider(settings.mock_provider_url)
        log.info("mock provider configured at %s", settings.mock_provider_url)

    if not providers:
        log.warning("no providers configured, using mock only")
        providers["mock"] = MockProvider("http://mock-provider:9000")

    default = settings.default_provider if settings.default_provider in providers else next(iter(providers))
    _router = Router(providers, default)

    if settings.cache_enabled:
        _cache = SemanticCache(_redis, threshold=settings.cache_similarity_threshold)
        log.info("semantic cache enabled (threshold=%.2f)", settings.cache_similarity_threshold)


@app.on_event("shutdown")
async def _shutdown() -> None:
    if _router:
        for p in _router._providers.values():
            await p.close()
    if _redis:
        await _redis.aclose()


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
        request, _router, _cache, _redis, settings.guardrails_enabled
    )


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ai-service"}


@app.get("/cache/metrics")
async def cache_metrics(request: Request):
    denied = await _check_internal_token(request)
    if denied:
        return denied
    if _cache is None:
        return {"enabled": False}
    metrics = await _cache.get_metrics()
    metrics["enabled"] = True
    metrics["threshold"] = settings.cache_similarity_threshold
    return metrics


if settings.test_hooks:

    @app.get("/api/eval/providers")
    async def eval_providers():
        return {
            "providers": list(_router._providers.keys()),
            "breakers": _router.breaker_states(),
            "cache_enabled": settings.cache_enabled,
            "guardrails_enabled": settings.guardrails_enabled,
        }

    @app.post("/api/eval/team")
    async def eval_team(request: Request):
        body = await request.json()
        tenant_id = body.get("tenant_id")
        return {"tenant_id": tenant_id, "status": "ok", "providers": list(_router._providers.keys())}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=settings.listen_port)
