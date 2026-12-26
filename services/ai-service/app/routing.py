from __future__ import annotations

import logging
from typing import Any

import redis.asyncio as aioredis

from .config import DEFAULT_MODEL, MODEL_PREFIXES, POLICY_DEFAULT, POLICY_RANKS
from .health_checker import HealthChecker
from .providers.circuit_breaker import CircuitBreaker
from .providers.openai_provider import OpenAIProvider
from .providers.rate_limiter import ProviderRateLimiter

log = logging.getLogger(__name__)


class Router:
    def __init__(
        self, providers: dict[str, OpenAIProvider], default: str, rdb: aioredis.Redis,
        rpm_limits: dict[str, int], health_checker: HealthChecker | None = None,
    ):
        self._providers = providers
        self._default = default
        self._rate_limiter = ProviderRateLimiter(rdb, rpm_limits)
        self._health_checker = health_checker
        self.breakers = {name: CircuitBreaker(rdb, name) for name in providers}

    @staticmethod
    def resolve_model(model: str) -> str:
        return DEFAULT_MODEL if model in ("", "auto") else model

    def provider_for_model(self, model: str) -> str:
        lower = model.lower()
        return next((name for name, prefixes in MODEL_PREFIXES.items() if lower.startswith(prefixes)), self._default)

    def ordered_providers(self, model: str, policy: str = POLICY_DEFAULT) -> list[tuple[str, OpenAIProvider]]:
        """Every provider to try, best first: the policy's ranking (or the model's own provider), then
        the rest. Providers that fail their health check go last."""
        ranked = POLICY_RANKS.get(policy) or (self.provider_for_model(model),)
        names = [n for n in dict.fromkeys([*ranked, *self._providers]) if n in self._providers]
        if self._health_checker:
            names.sort(key=self._health_checker.is_healthy, reverse=True)
        return [(name, self._providers[name]) for name in names]

    async def may_call(self, name: str) -> bool:
        """Ask right before calling a provider: this uses up its rate limit, or its one trial request."""
        if not await self.breakers[name].allows():
            log.warning("circuit open for %s, skipping", name)
            return False
        return await self._rate_limiter.acquire(name)

    async def breaker_states(self) -> list[dict[str, Any]]:
        return [await b.to_dict() for b in self.breakers.values()]

    def health_states(self) -> list[dict[str, Any]]:
        return self._health_checker.all_health() if self._health_checker else []
