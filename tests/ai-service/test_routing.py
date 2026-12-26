import httpx
import pytest
from conftest import Upstream

from app import health_checker
from app.config import BREAKER_FAILURE_THRESHOLD, PROVIDER_RPM_WINDOW
from app.providers import rate_limiter
from app.providers.circuit_breaker import CircuitBreaker
from app.providers.rate_limiter import ProviderRateLimiter

pytestmark = pytest.mark.asyncio
ALL = ("openai", "gemini", "groq", "llamacpp", "ollama", "mock")


def names(platform, *args, **kwargs):
    return [name for name, _ in platform.router.ordered_providers(*args, **kwargs)]


async def test_order_of_providers(platform):
    platform.providers(**{name: Upstream() for name in ALL})
    assert platform.router.resolve_model("auto") == platform.router.resolve_model("") == "gpt-4o-mini"
    for model, first in {"gpt-4o": "openai", "gemini-flash-latest": "gemini", "qwen2.5-llamacpp": "llamacpp", "qwen/qwen3.8-27b": "groq", "Qwen2.5:3b": "ollama", "unknown": "openai"}.items():
        assert names(platform, model)[0] == first and len(names(platform, model)) == len(ALL)
    assert names(platform, "gpt-4o", policy="cheapest")[:2] == ["llamacpp", "ollama"]
    assert names(platform, "gpt-4o", policy="fastest")[0] == "groq"


async def test_unhealthy_providers_go_last(platform):
    platform.providers(openai=Upstream(httpx.Response(503)), mock=Upstream())
    checker = health_checker.HealthChecker(platform.router._providers, interval=30)
    platform.router._health_checker = checker
    for _ in range(health_checker.UNHEALTHY_AFTER_FAILURES):
        assert names(platform, "gpt-4o") == ["openai", "mock"]
        for name in ("openai", "mock"):
            await checker._check_provider(name)
    assert names(platform, "gpt-4o") == ["mock", "openai"]
    assert platform.upstreams["mock"].requests[0] == "/v1/models"  # costs no tokens
    states = (await platform.client.get("/health/providers")).json()["providers"]
    assert [(s["name"], s["healthy"], s["consecutive_failures"]) for s in states] == [("openai", False, 3), ("mock", True, 0)]


async def test_health_checker_runs_until_stopped(platform):
    checker = health_checker.HealthChecker(platform.router._providers, interval=0)
    checker.start()
    while not platform.upstreams["mock"].requests:
        await health_checker.asyncio.sleep(0)
    await checker.stop()
    assert checker._task.done()


async def test_breaker_is_shared_and_lets_one_trial_through(rdb):
    one, two = CircuitBreaker(rdb, "p"), CircuitBreaker(rdb, "p")  # two worker processes
    for i in range(BREAKER_FAILURE_THRESHOLD):
        assert await two.allows()
        await (one if i % 2 else two).record_failure()
    assert not await one.allows() and not await two.allows()
    for outcome, state in (("record_failure", "open"), ("record_success", "closed")):
        await rdb.delete("breaker:p:open")  # the recovery time is over
        assert (await one.to_dict())["state"] == "half_open"
        assert [await one.allows(), await two.allows()] == [True, False]
        await getattr(one, outcome)()
        assert (await two.to_dict())["state"] == state


async def test_success_clears_the_failure_count(rdb):
    breaker = CircuitBreaker(rdb, "p")
    for _ in range(BREAKER_FAILURE_THRESHOLD - 1):
        await breaker.record_failure()
    await breaker.record_success()
    await breaker.record_failure()
    assert (await breaker.to_dict())["failures"] == 1 and await breaker.allows()


async def test_rate_limit_window(rdb, monkeypatch):
    limiter, now = ProviderRateLimiter(rdb, {"p": 2}), 1000.0
    monkeypatch.setattr(rate_limiter.time, "time", lambda: now)
    assert [await limiter.acquire("p") for _ in range(3)] == [True, True, False]
    assert await limiter.acquire("no limit")
    now += PROVIDER_RPM_WINDOW + 1
    assert await limiter.acquire("p")


async def test_a_request_uses_up_only_the_limit_of_the_provider_it_calls(platform):
    platform.providers(openai=Upstream(), mock=Upstream())
    platform.router._rate_limiter = ProviderRateLimiter(platform.rdb, {"openai": 1, "mock": 1})
    used = [(await platform.ask(f"q{i}", model="gpt-4o")).headers.get("X-Tomato-Provider") for i in range(3)]
    assert used == ["openai", "mock", None]
