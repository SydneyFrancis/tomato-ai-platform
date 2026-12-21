from __future__ import annotations

import logging

try:
    import orjson
    def _dumps(obj: dict) -> str:
        return orjson.dumps(obj).decode()
    def _loads(raw: str) -> dict:
        return orjson.loads(raw)
except ImportError:
    import json
    _dumps = json.dumps
    _loads = json.loads

import redis.asyncio as aioredis

from .config import CACHE_TTL_SECONDS

log = logging.getLogger(__name__)


class SemanticCache:
    def __init__(self, redis: aioredis.Redis, ttl: int = CACHE_TTL_SECONDS):
        self._redis = redis
        self._ttl = ttl

    async def get(self, key: str) -> dict | None:
        raw = await self._redis.get(key)
        if raw is None:
            return None
        try:
            return _loads(raw)
        except (ValueError, TypeError):
            log.warning("corrupt cache entry for %s", key)
            return None

    async def put(self, key: str, response: dict) -> None:
        await self._redis.set(key, _dumps(response), ex=self._ttl)
