"""Numbers for the dashboard, from the trace streams in Redis."""

from __future__ import annotations

import time

import redis.asyncio as aioredis

from ..analytics import summarize
from ..redis_keys import TRACE_STREAM, key, parse_trace
from .teams import TeamStore


class DashboardStore:
    """Only reads. Which tenants a session covers is the team store's to say."""

    def __init__(self, redis: aioredis.Redis, teams: TeamStore):
        self.r = redis
        self._teams = teams

    async def _trace_events(self, tenant_id: int, count: int | None = None, since_ms: int = 0) -> list[tuple[str, dict]]:
        """Newest first, across every tenant the session covers."""
        async with self.r.pipeline(transaction=False) as pipe:
            for tid in await self._teams.tenants_in(tenant_id):
                pipe.xrevrange(key(TRACE_STREAM, tid), min=since_ms or "-", count=count)
            streams = await pipe.execute()
        events = [
            (entry_id, event) for stream in streams for entry_id, fields in stream
            if (event := parse_trace(fields)) is not None
        ]
        events.sort(key=lambda e: tuple(map(int, e[0].split("-"))), reverse=True)
        return events[:count]

    async def read_traces(self, tenant_id: int, count: int = 50) -> list[dict]:
        return [{**ev, "_id": entry_id} for entry_id, ev in await self._trace_events(tenant_id, count)]

    async def dashboard_stats(self, tenant_id: int) -> dict:
        covered = await self._teams.tenants_in(tenant_id)
        teams = [t for t in await self._teams.list_teams() if t["tenant_id"] in covered]
        async with self.r.pipeline(transaction=False) as pipe:
            for tid in covered:
                pipe.xlen(key(TRACE_STREAM, tid))
            trace_counts = await pipe.execute()
        return {
            "total_teams": len(teams),
            "active_teams": sum(t["status"] == "active" for t in teams),
            "total_tokens_used": sum(t["tok_used"] for t in teams),
            "total_inr_used_micro": sum(t["inr_used_micro"] for t in teams),
            "trace_events": sum(trace_counts),
        }

    async def dashboard_analytics(self, tenant_id: int, window_seconds: int = 3600) -> dict:
        since_ms = int((time.time() - window_seconds) * 1000)
        events = await self._trace_events(tenant_id, since_ms=since_ms)
        return {"window_seconds": window_seconds, **summarize(events)}
