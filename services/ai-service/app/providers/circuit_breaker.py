"""Circuit breaker for one provider, shared by every ai-service process through Redis.

closed     requests go through; failures in a row are counted, and a success clears the count
open       after BREAKER_FAILURE_THRESHOLD failures nothing is sent for BREAKER_RECOVERY_SECONDS
half_open  then one trial request is let through: success closes the breaker, failure opens it again
"""

from __future__ import annotations

import redis.asyncio as aioredis

from ..config import BREAKER_FAILURE_THRESHOLD, BREAKER_RECOVERY_SECONDS

STATE_CLOSED = "closed"
STATE_OPEN = "open"
STATE_HALF_OPEN = "half_open"
KEY_PREFIX = "breaker:"


class CircuitBreaker:
    def __init__(self, rdb: aioredis.Redis, name: str):
        self._rdb = rdb
        self._name = name
        self._failures = f"{KEY_PREFIX}{name}:failures"
        self._open = f"{KEY_PREFIX}{name}:open"
        self._trial = f"{KEY_PREFIX}{name}:trial"
        self._rate_limited = f"{KEY_PREFIX}{name}:rate_limited"

    async def _read(self) -> tuple[str, int, int]:
        """State, failures in a row, and 429s since the last success."""
        failures, is_open, rate_limited = await self._rdb.mget(self._failures, self._open, self._rate_limited)
        failures = int(failures or 0)
        if is_open:
            state = STATE_OPEN
        else:
            state = STATE_HALF_OPEN if failures >= BREAKER_FAILURE_THRESHOLD else STATE_CLOSED
        return state, failures, int(rate_limited or 0)

    async def allows(self) -> bool:
        """Whether to send this request. When half-open, only one caller gets a yes."""
        state, _, _ = await self._read()
        if state == STATE_HALF_OPEN:
            return bool(await self._rdb.set(self._trial, 1, nx=True, ex=BREAKER_RECOVERY_SECONDS))
        return state == STATE_CLOSED

    async def record_success(self) -> None:
        await self._rdb.delete(self._failures, self._open, self._trial, self._rate_limited)

    async def record_failure(self) -> None:
        if await self._rdb.incr(self._failures) >= BREAKER_FAILURE_THRESHOLD:
            await self._rdb.set(self._open, 1, ex=BREAKER_RECOVERY_SECONDS)
            await self._rdb.delete(self._trial)

    async def record_rate_limit(self) -> None:
        await self._rdb.incr(self._rate_limited)

    async def to_dict(self) -> dict:
        state, failures, rate_limited = await self._read()
        return {
            "name": self._name, "state": state, "failures": failures,
            "rate_limited": rate_limited, "threshold": BREAKER_FAILURE_THRESHOLD,
        }
