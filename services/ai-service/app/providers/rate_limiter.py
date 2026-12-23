"""Per-provider sliding-window rate limiter backed by Redis.

Tracks requests-per-minute to each upstream provider (OpenAI, Gemini)
so the platform avoids hitting the provider's own RPM limit. When the
window is exhausted, the provider is skipped and the next candidate
is tried — no waiting, no wasted quota.
"""
from __future__ import annotations

import logging
import time

import redis.asyncio as aioredis

from ..config import PROVIDER_RPM_WINDOW

log = logging.getLogger(__name__)

KEY_PREFIX = "provider_rpm:"


class ProviderRateLimiter:
    def __init__(self, rdb: aioredis.Redis, limits: dict[str, int]):
        self._rdb = rdb
        self._limits = limits

    async def acquire(self, provider: str) -> bool:
        limit = self._limits.get(provider, 0)
        if limit <= 0:
            return True

        key = KEY_PREFIX + provider
        now = time.time()
        window_start = now - PROVIDER_RPM_WINDOW

        pipe = self._rdb.pipeline(transaction=True)
        pipe.zremrangebyscore(key, 0, window_start)
        pipe.zcard(key)
        pipe.zadd(key, {str(now): now})
        pipe.expire(key, PROVIDER_RPM_WINDOW + 1)
        results = await pipe.execute()
        count = results[1]

        if count >= limit:
            await self._rdb.zrem(key, str(now))
            log.warning("provider %s at RPM limit (%d/%d), skipping", provider, count, limit)
            return False
        return True

    async def current_usage(self, provider: str) -> dict:
        limit = self._limits.get(provider, 0)
        key = KEY_PREFIX + provider
        now = time.time()
        await self._rdb.zremrangebyscore(key, 0, now - PROVIDER_RPM_WINDOW)
        count = await self._rdb.zcard(key)
        return {"provider": provider, "rpm_used": count, "rpm_limit": limit}
