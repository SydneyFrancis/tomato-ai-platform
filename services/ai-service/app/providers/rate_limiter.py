"""Per-provider sliding-window rate limiter backed by Redis.

Tracks requests-per-minute to each upstream provider so the platform
avoids hitting the provider's own RPM limit. When the window is full,
the provider is skipped and the next candidate is tried.
"""
from __future__ import annotations

import logging
import secrets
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
        entry = f"{now}:{secrets.token_hex(4)}"  # two requests can have the same time

        pipe = self._rdb.pipeline(transaction=True)
        pipe.zremrangebyscore(key, 0, now - PROVIDER_RPM_WINDOW)
        pipe.zcard(key)
        pipe.zadd(key, {entry: now})
        pipe.expire(key, PROVIDER_RPM_WINDOW + 1)
        _, count, *_ = await pipe.execute()
        if count >= limit:
            await self._rdb.zrem(key, entry)
            log.warning("provider %s at RPM limit (%d/%d), skipping", provider, count, limit)
            return False
        return True
