"""Dashboard numbers worked out from trace events."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .redis_keys import PLATFORM

ERROR_STATUS = 400
BUCKET_SECONDS = 60


@dataclass
class _Group:
    """Requests counted together: a team, a provider, a minute, or everything."""

    requests: int = 0
    errors: int = 0
    tokens: int = 0
    cost_micro: int = 0
    cache_hits: int = 0
    fallbacks: int = 0
    latencies: list[float] = field(default_factory=list)

    def add(self, latency: float, failed: bool, tokens: int, cost_micro: int = 0,
            cache_hit: bool = False, fallback: bool = False) -> None:
        self.requests += 1
        self.errors += failed
        self.tokens += tokens
        self.cost_micro += cost_micro
        self.cache_hits += cache_hit
        self.fallbacks += fallback
        self.latencies.append(latency)

    def percentile(self, p: int) -> float:
        ordered = sorted(self.latencies)
        return round(ordered[min(len(ordered) * p // 100, len(ordered) - 1)], 1) if ordered else 0.0

    @property
    def counts(self) -> dict:
        return {"requests": self.requests, "errors": self.errors}

    @property
    def rates(self) -> dict:
        return {
            "error_rate": round(self.errors / self.requests * 100, 1) if self.requests else 0,
            "latency": {f"p{p}": self.percentile(p) for p in (50, 95, 99)},
        }


def _event_seconds(entry_id: str, event: dict) -> float:
    try:
        return float(event.get("ts", 0))
    except (ValueError, TypeError):
        return int(entry_id.split("-")[0]) / 1000


def summarize(events: list[tuple[str, dict]]) -> dict:
    """Totals, and the same numbers by team, provider, model and minute."""
    total = _Group()
    teams: dict[int, _Group] = defaultdict(_Group)
    providers: dict[str, _Group] = defaultdict(_Group)
    minutes: dict[int, _Group] = defaultdict(_Group)
    models: Counter[str] = Counter()

    for entry_id, event in events:
        if "latency_ms" not in event:
            continue
        latency = float(event["latency_ms"])
        failed = int(event.get("status", 0)) >= ERROR_STATUS
        tokens = int(event.get("prompt_tokens", 0)) + int(event.get("completion_tokens", 0))
        cost = int(event.get("cost_micro", 0))
        cache_hit = str(event.get("cache_hit", "")).lower() in ("true", "1")
        fallback = str(event.get("fallback", "")).lower() in ("true", "1")
        minute = int(_event_seconds(entry_id, event) // BUCKET_SECONDS) * BUCKET_SECONDS
        for group in (
            total, teams[event.get("tenant_id", PLATFORM)], providers[event.get("provider") or "none"], minutes[minute],
        ):
            group.add(latency, failed, tokens, cost, cache_hit, fallback)
        models[event.get("model") or "none"] += 1

    return {
        "total_requests": total.requests, "total_errors": total.errors, **total.rates,
        "total_cost_micro": total.cost_micro,
        "cache_hit_rate": round(total.cache_hits / total.requests * 100, 1) if total.requests else 0,
        "fallback_rate": round(total.fallbacks / total.requests * 100, 1) if total.requests else 0,
        "by_team": {
            tid: {**g.counts, **g.rates, "tokens": g.tokens, "cost_micro": g.cost_micro}
            for tid, g in teams.items()
        },
        "by_provider": {name: {**g.counts, **g.rates} for name, g in providers.items()},
        "by_model": dict(models),
        "timeline": [
            {"ts": ts, **g.counts, "p50": g.percentile(50), "p95": g.percentile(95)}
            for ts, g in sorted(minutes.items())
        ],
    }
