from __future__ import annotations

import hashlib
import logging
import struct
import time

import numpy as np

try:
    import orjson
    def _dumps(obj: dict | list) -> bytes:
        return orjson.dumps(obj)
    def _loads(raw: bytes | str) -> dict | list:
        return orjson.loads(raw)
except ImportError:
    import json
    def _dumps(obj):
        return json.dumps(obj).encode()
    def _loads(raw):
        return json.loads(raw)

import redis.asyncio as aioredis

from .config import CACHE_TTL_SECONDS, PLATFORM_TENANT

log = logging.getLogger(__name__)

EMBED_DIM = 256
MAX_ENTRIES_PER_TENANT = 200
SIMILARITY_THRESHOLD_DEFAULT = 0.98
CACHE_PREFIX = "sem_cache:"
SHARED_CACHE_KEY = "sem_cache:shared"
METRICS_PREFIX = "cache_metrics:"
TENANTS_KEY = "tenants"
HITS = "hits"
MISSES = "misses"
SHARED_HITS = "shared_hits"


def _normalize_text(messages: list[dict], model: str) -> str:
    parts = [model.lower()]
    for m in messages:
        role = m.get("role", "")
        content = m.get("content", "")
        if isinstance(content, str):
            content = " ".join(content.lower().split())
        parts.append(f"{role}:{content}")
    return "\n".join(parts)


def _embed(text: str) -> np.ndarray:
    vec = np.zeros(EMBED_DIM, dtype=np.float32)
    text = text.lower()
    for i in range(len(text) - 2):
        trigram = text[i:i + 3]
        h = int(hashlib.md5(trigram.encode(), usedforsecurity=False).hexdigest()[:8], 16)
        idx = h % EMBED_DIM
        sign = 1.0 if (h >> 16) & 1 == 0 else -1.0
        vec[idx] += sign
    norm = np.linalg.norm(vec)
    if norm > 0:
        vec /= norm
    return vec


def _vec_to_bytes(vec: np.ndarray) -> bytes:
    return vec.tobytes()


def _vec_from_bytes(raw: bytes) -> np.ndarray:
    return np.frombuffer(raw, dtype=np.float32).copy()


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


class SemanticCache:
    def __init__(
        self,
        redis: aioredis.Redis,
        ttl: int = CACHE_TTL_SECONDS,
        threshold: float = SIMILARITY_THRESHOLD_DEFAULT,
        shared_cache_enabled: bool = True,
    ):
        self._redis = redis
        self._ttl = ttl
        self._threshold = threshold
        self._shared_enabled = shared_cache_enabled

    async def _search_hash(
        self, cache_key: str, query_vec: np.ndarray,
    ) -> tuple[float, dict | None]:
        entries = await self._redis.hgetall(cache_key)
        if not entries:
            return -1.0, None
        best_score = -1.0
        best_entry = None
        for _entry_id, raw in entries.items():
            try:
                entry = _loads(raw)
                stored_vec = _vec_from_bytes(bytes.fromhex(entry["vec"]))
                score = _cosine(query_vec, stored_vec)
                if score > best_score:
                    best_score = score
                    best_entry = entry
            except (KeyError, ValueError, TypeError):
                continue
        return best_score, best_entry

    async def get(self, model: str, messages: list[dict], tenant_id: int = PLATFORM_TENANT) -> dict | None:
        text = _normalize_text(messages, model)
        query_vec = _embed(text)
        metrics_key = f"{METRICS_PREFIX}{tenant_id}"

        score, entry = await self._search_hash(f"{CACHE_PREFIX}{tenant_id}", query_vec)
        if score >= self._threshold and entry is not None:
            age = time.time() - entry.get("ts", 0)
            if age < self._ttl:
                log.info("semantic cache hit (score=%.3f, tenant=%s)", score, tenant_id)
                await self._redis.hincrby(metrics_key, HITS, 1)
                return entry["resp"]

        if self._shared_enabled:
            score, entry = await self._search_hash(SHARED_CACHE_KEY, query_vec)
            if score >= self._threshold and entry is not None:
                age = time.time() - entry.get("ts", 0)
                if age < self._ttl:
                    log.info("shared cache hit (score=%.3f, tenant=%s)", score, tenant_id)
                    await self._redis.hincrby(metrics_key, SHARED_HITS, 1)
                    return entry["resp"]

        await self._redis.hincrby(metrics_key, MISSES, 1)
        return None

    async def put(
        self,
        model: str,
        messages: list[dict],
        response: dict,
        tenant_id: int = PLATFORM_TENANT,
    ) -> None:
        text = _normalize_text(messages, model)
        query_vec = _embed(text)
        entry_id = hashlib.sha256(text.encode()).hexdigest()[:16]
        cache_key = f"{CACHE_PREFIX}{tenant_id}"

        entry = {
            "vec": _vec_to_bytes(query_vec).hex(),
            "resp": response,
            "ts": time.time(),
        }
        await self._redis.hset(cache_key, entry_id, _dumps(entry))

        count = await self._redis.hlen(cache_key)
        if count > MAX_ENTRIES_PER_TENANT:
            all_entries = await self._redis.hgetall(cache_key)
            by_ts = []
            for eid, raw in all_entries.items():
                try:
                    e = _loads(raw)
                    by_ts.append((e.get("ts", 0), eid))
                except (ValueError, TypeError):
                    by_ts.append((0, eid))
            by_ts.sort()
            evict = [eid for _, eid in by_ts[: count - MAX_ENTRIES_PER_TENANT]]
            if evict:
                await self._redis.hdel(cache_key, *evict)

        await self._redis.expire(cache_key, self._ttl * 2)

        if self._shared_enabled:
            await self._redis.hset(SHARED_CACHE_KEY, entry_id, _dumps(entry))
            shared_count = await self._redis.hlen(SHARED_CACHE_KEY)
            if shared_count > MAX_ENTRIES_PER_TENANT * 5:
                all_shared = await self._redis.hgetall(SHARED_CACHE_KEY)
                by_ts = []
                for eid, raw in all_shared.items():
                    try:
                        e = _loads(raw)
                        by_ts.append((e.get("ts", 0), eid))
                    except (ValueError, TypeError):
                        by_ts.append((0, eid))
                by_ts.sort()
                evict = [eid for _, eid in by_ts[: shared_count - MAX_ENTRIES_PER_TENANT * 5]]
                if evict:
                    await self._redis.hdel(SHARED_CACHE_KEY, *evict)
            await self._redis.expire(SHARED_CACHE_KEY, self._ttl * 2)

    async def get_metrics(self) -> dict:
        """Totals over all tenants."""
        tenant_ids = [PLATFORM_TENANT, *await self._redis.hkeys(TENANTS_KEY)]
        counts = [await self._redis.hgetall(f"{METRICS_PREFIX}{tid}") for tid in tenant_ids]
        hits = sum(int(c.get(HITS, 0)) for c in counts)
        shared_hits = sum(int(c.get(SHARED_HITS, 0)) for c in counts)
        misses = sum(int(c.get(MISSES, 0)) for c in counts)
        total = hits + shared_hits + misses
        return {
            "hits": hits,
            "shared_hits": shared_hits,
            "misses": misses,
            "total": total,
            "hit_rate": round((hits + shared_hits) / total, 3) if total > 0 else 0.0,
        }
