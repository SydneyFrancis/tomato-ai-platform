"""Proactive provider health checks.

Pings each provider on a fixed interval with a lightweight completion request.
Latency and availability are tracked so the router can prefer healthy, fast
providers even before the circuit breaker trips.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

HEALTH_PROBE_BODY: dict[str, Any] = {
    "model": "gpt-4o-mini",
    "messages": [{"role": "user", "content": "ping"}],
    "max_tokens": 1,
}


@dataclass
class ProviderHealth:
    name: str
    healthy: bool = True
    latency_ms: float = 0.0
    last_check: float = 0.0
    consecutive_failures: int = 0
    _recent_latencies: list[float] = field(default_factory=list)

    @property
    def avg_latency_ms(self) -> float:
        if not self._recent_latencies:
            return 0.0
        return sum(self._recent_latencies) / len(self._recent_latencies)

    def record_success(self, latency_ms: float) -> None:
        self.healthy = True
        self.latency_ms = latency_ms
        self.last_check = time.monotonic()
        self.consecutive_failures = 0
        self._recent_latencies.append(latency_ms)
        if len(self._recent_latencies) > 10:
            self._recent_latencies.pop(0)

    def record_failure(self) -> None:
        self.consecutive_failures += 1
        self.last_check = time.monotonic()
        if self.consecutive_failures >= 3:
            self.healthy = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "healthy": self.healthy,
            "latency_ms": round(self.latency_ms, 1),
            "avg_latency_ms": round(self.avg_latency_ms, 1),
            "consecutive_failures": self.consecutive_failures,
        }


class HealthChecker:
    def __init__(self, providers: dict[str, Any], interval: int = 30):
        self._providers = providers
        self._interval = interval
        self._health: dict[str, ProviderHealth] = {
            name: ProviderHealth(name=name) for name in providers
        }
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())
            log.info("health checker started, interval=%ds", self._interval)

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("health checker stopped")

    def get_health(self, name: str) -> ProviderHealth | None:
        return self._health.get(name)

    def all_health(self) -> list[dict[str, Any]]:
        return [h.to_dict() for h in self._health.values()]

    def is_healthy(self, name: str) -> bool:
        h = self._health.get(name)
        return h.healthy if h else True

    async def _check_provider(self, name: str) -> None:
        provider = self._providers.get(name)
        if provider is None:
            return
        health = self._health[name]
        start = time.monotonic()
        try:
            await provider.chat(HEALTH_PROBE_BODY)
            latency_ms = (time.monotonic() - start) * 1000
            health.record_success(latency_ms)
        except Exception:
            health.record_failure()
            log.debug("health check failed for %s", name)

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.gather(
                    *(self._check_provider(name) for name in self._providers),
                    return_exceptions=True,
                )
            except asyncio.CancelledError:
                break
            except Exception:
                log.debug("health check loop error")
            await asyncio.sleep(self._interval)
