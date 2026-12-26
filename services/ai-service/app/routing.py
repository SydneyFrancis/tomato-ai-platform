from __future__ import annotations

import logging
from typing import Any

from .config import (
    DEFAULT_MODEL,
    GEMINI_MODELS,
    GROQ_MODELS,
    OLLAMA_MODELS,
    OPENAI_MODELS,
    POLICY_CHEAPEST,
    POLICY_FASTEST,
    POLICY_QUALITY,
    PROVIDER_GEMINI,
    PROVIDER_GROQ,
    PROVIDER_LLAMACPP,
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI,
    PROVIDER_RANK_CHEAPEST,
    PROVIDER_RANK_FASTEST,
    PROVIDER_RANK_QUALITY,
)
from .health_checker import HealthChecker
from .providers.base import Provider
from .providers.circuit_breaker import CircuitBreaker
from .providers.rate_limiter import ProviderRateLimiter

log = logging.getLogger(__name__)


class Router:
    def __init__(
        self,
        providers: dict[str, Provider],
        default: str = PROVIDER_OPENAI,
        rate_limiter: ProviderRateLimiter | None = None,
        health_checker: HealthChecker | None = None,
    ):
        self._providers = providers
        self._breakers: dict[str, CircuitBreaker] = {
            name: CircuitBreaker(name) for name in providers
        }
        self._default = default
        self._rate_limiter = rate_limiter
        self._health_checker = health_checker

    def resolve_model(self, model: str) -> str:
        if not model or model == "auto":
            return DEFAULT_MODEL
        return model

    def provider_for_model(self, model: str) -> str:
        lower = model.lower()
        if any(lower.startswith(m) for m in OPENAI_MODELS):
            return PROVIDER_OPENAI
        if any(lower.startswith(m) for m in GEMINI_MODELS):
            return PROVIDER_GEMINI
        if any(lower.startswith(m) for m in GROQ_MODELS):
            return PROVIDER_GROQ
        if any(lower.startswith(m) for m in OLLAMA_MODELS):
            return PROVIDER_OLLAMA
        return self._default

    def _policy_order(self, model: str, policy: str) -> list[str]:
        if policy == POLICY_CHEAPEST:
            return list(PROVIDER_RANK_CHEAPEST)
        if policy == POLICY_FASTEST:
            return list(PROVIDER_RANK_FASTEST)
        if policy == POLICY_QUALITY:
            return list(PROVIDER_RANK_QUALITY)
        primary = self.provider_for_model(model)
        return [primary] + [n for n in self._providers if n != primary]

    async def ordered_providers(
        self, model: str, chaos_fail: str | None = None,
        policy: str = "default",
    ) -> list[tuple[str, Provider]]:
        order = self._policy_order(model, policy)
        for name in self._providers:
            if name not in order:
                order.append(name)

        healthy = []
        degraded = []
        for name in order:
            if chaos_fail and name == chaos_fail:
                log.info("chaos: skipping provider %s", name)
                continue
            provider = self._providers.get(name)
            if provider is None:
                continue
            breaker = self._breakers.get(name)
            if breaker and not breaker.allows:
                log.warning("circuit open for %s, skipping", name)
                continue
            if self._rate_limiter and not await self._rate_limiter.acquire(name):
                continue
            if self._health_checker and not self._health_checker.is_healthy(name):
                log.warning("health check: %s unhealthy, deprioritising", name)
                degraded.append((name, provider))
                continue
            healthy.append((name, provider))
        result = healthy + degraded
        if policy != "default":
            log.info("routing policy=%s, order=%s", policy, [n for n, _ in result])
        return result

    def record_success(self, name: str) -> None:
        if name in self._breakers:
            self._breakers[name].record_success()

    def record_failure(self, name: str) -> None:
        if name in self._breakers:
            self._breakers[name].record_failure()

    def record_rate_limit(self, name: str) -> None:
        if name in self._breakers:
            self._breakers[name].record_rate_limit()

    def breaker_states(self) -> list[dict[str, Any]]:
        return [b.to_dict() for b in self._breakers.values()]

    def health_states(self) -> list[dict[str, Any]]:
        if self._health_checker:
            return self._health_checker.all_health()
        return []
