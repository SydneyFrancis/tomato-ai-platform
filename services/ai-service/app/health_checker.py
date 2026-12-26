"""Proactive provider health checks.

Asks each provider for its model list on a fixed interval, which costs no tokens.
Latency and availability are tracked so the router can prefer healthy
providers even before the circuit breaker trips.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .providers.openai_provider import OpenAIProvider

log = logging.getLogger(__name__)

LATENCY_SAMPLES = 10
UNHEALTHY_AFTER_FAILURES = 3


@dataclass
class ProviderHealth:
    name: str
    healthy: bool = True
    consecutive_failures: int = 0
    _latencies: deque[float] = field(default_factory=lambda: deque(maxlen=LATENCY_SAMPLES))

    def record_success(self, latency_ms: float) -> None:
        self.healthy = True
        self.consecutive_failures = 0
        self._latencies.append(latency_ms)

    def record_failure(self) -> None:
        self.consecutive_failures += 1
        if self.consecutive_failures >= UNHEALTHY_AFTER_FAILURES:
            self.healthy = False

    def to_dict(self) -> dict[str, Any]:
        latencies = self._latencies or [0.0]
        return {
            "name": self.name,
            "healthy": self.healthy,
            "latency_ms": round(latencies[-1], 1),
            "avg_latency_ms": round(sum(latencies) / len(latencies), 1),
            "consecutive_failures": self.consecutive_failures,
        }


class HealthChecker:
    def __init__(self, providers: dict[str, OpenAIProvider], interval: int):
        self._providers = providers
        self._interval = interval
        self._health = {name: ProviderHealth(name) for name in providers}
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())
        log.info("health checker started, interval=%ds", self._interval)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        log.info("health checker stopped")

    def all_health(self) -> list[dict[str, Any]]:
        return [h.to_dict() for h in self._health.values()]

    def is_healthy(self, name: str) -> bool:
        return self._health[name].healthy

    async def _check_provider(self, name: str) -> None:
        start = time.monotonic()
        try:
            await self._providers[name].ping()
            self._health[name].record_success((time.monotonic() - start) * 1000)
        except Exception:
            self._health[name].record_failure()
            log.debug("health check failed for %s", name)

    async def _loop(self) -> None:
        while True:
            await asyncio.gather(*(self._check_provider(name) for name in self._providers))
            await asyncio.sleep(self._interval)
