"""Semantic cache backed by pgvector in Postgres.

Two prompts may share an answer only when everything that can change the answer is identical: the
model, the parameters, the tools, the earlier messages, and every word of the last message that
carries meaning (names, amounts, dates, "not"). All of that is in context_hash. Similarity then
only decides about what is left: punctuation, capitals, and openings such as "Hi, could you please".

So "offer for Asha, Rs 1200" never answers "offer for Ravi, Rs 9800", however alike they look.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import numpy as np
import redis.asyncio as aioredis
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import async_sessionmaker

from .database import lookup, tenant_session
from .schemas import PASSTHROUGH_FIELDS

log = logging.getLogger(__name__)

EMBED_DIM = 256
STATS_KEY = "cache.stats"
TOKEN = re.compile(r"\w+|[^\w\s]")
# Openings and endings that do not change what is asked: "Hi, could you please explain X? Thanks!"
LEAD_IN = re.compile(
    r"^(?:\W*(?:hi|hello|hey|please|kindly|(?:can|could) you"
    r"|tell me(?=\W+(?:what|who|whom|whose|which|when|where|why|how|if|whether)\b))\b)+"
)
# Ways to ask for the same explanation: "What is X", "Explain X", "Tell me about X"
EXPLAIN = re.compile(r"^\W*(?:what (?:is|are)|explain|describe|tell me about|(?:give me )?information (?:about|on))\b")
SIGN_OFF = re.compile(r"\W*\b(?:thanks|thank you)\W*$")
FILLER = frozenset("the please kindly . , ! ? ; : ' \"".split())

FIND_ANSWER = sa_text(
    "SELECT response, 1 - (embedding <=> CAST(:vec AS vector)) AS score "
    "FROM cache_entries "
    "WHERE tenant_id = :tid AND context_hash = :ctx AND expires_at > now() "
    "ORDER BY embedding <=> CAST(:vec AS vector) LIMIT 1"
)
SAVE_ANSWER = sa_text(
    "INSERT INTO cache_entries (tenant_id, context_hash, text_hash, embedding, response, expires_at) "
    "VALUES (:tid, :ctx, :txt, CAST(:vec AS vector), CAST(:resp AS jsonb), now() + make_interval(secs => :ttl)) "
    "ON CONFLICT (tenant_id, context_hash, text_hash) "
    "DO UPDATE SET response = EXCLUDED.response, expires_at = EXCLUDED.expires_at"
)
DROP_EXPIRED = sa_text("DELETE FROM cache_entries WHERE tenant_id = :tid AND expires_at < now()")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _meaning(text: str) -> list[str]:
    """The words that must match, in order."""
    text = text.lower().replace("\u2019", "'").replace("what's", "what is")
    core = EXPLAIN.sub("explain", LEAD_IN.sub("", SIGN_OFF.sub("", text)))
    words = TOKEN.findall(text)
    return [t for t in TOKEN.findall(core) if t not in FILLER] or words


def _embed(text: str) -> np.ndarray:
    vec = np.zeros(EMBED_DIM, dtype=np.float32)
    for i in range(len(text) - 2):
        h = int(hashlib.md5(text[i:i + 3].encode(), usedforsecurity=False).hexdigest()[:8], 16)
        vec[h % EMBED_DIM] += 1.0 if (h >> 16) & 1 == 0 else -1.0
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


@dataclass(frozen=True)
class CacheKey:
    context_hash: str
    text_hash: str
    vector: str

    @classmethod
    def of(cls, req: dict[str, Any]) -> CacheKey | None:
        """None when the last message is not plain text (images, tool calls): those are never cached."""
        *earlier, last = req["messages"] or [{}]
        content = last.get("content")
        if not isinstance(content, str) or not content.strip():
            return None
        exact = {
            "model": req["model"].lower(),
            "params": {field: req[field] for field in (*PASSTHROUGH_FIELDS, "max_tokens")},
            "earlier": earlier,
            "last": {**last, "content": _meaning(content)},
        }
        wording = " ".join(content.lower().split())
        vector = "[" + ",".join(f"{x:.6f}" for x in _embed(wording)) + "]"
        return cls(_sha256(json.dumps(exact, sort_keys=True)), _sha256(wording), vector)


class SemanticCache:
    """Never raises: when Postgres is down or slow every lookup is a miss."""

    def __init__(self, db: async_sessionmaker, rdb: aioredis.Redis, threshold: float, ttl_seconds: int):
        self._db = db
        self._rdb = rdb
        self._threshold = threshold
        self._ttl_seconds = ttl_seconds

    async def get(self, key: CacheKey, tenant_id: int) -> dict | None:
        try:
            row = await lookup(self._closest(key, tenant_id))
            hit = row is not None and row.score >= self._threshold
            await self._rdb.hincrby(STATS_KEY, "hits" if hit else "misses", 1)
        except Exception:
            log.exception("cache lookup failed, treating it as a miss")
            return None
        return row.response if hit else None

    async def _closest(self, key: CacheKey, tenant_id: int) -> Any:
        async with tenant_session(self._db, tenant_id) as session:
            return (await session.execute(
                FIND_ANSWER, {"tid": tenant_id, "ctx": key.context_hash, "vec": key.vector},
            )).first()

    async def put(self, key: CacheKey, answer: dict, tenant_id: int) -> None:
        try:
            async with tenant_session(self._db, tenant_id) as session:
                await session.execute(SAVE_ANSWER, {
                    "tid": tenant_id, "ctx": key.context_hash, "txt": key.text_hash,
                    "vec": key.vector, "resp": json.dumps(answer), "ttl": self._ttl_seconds,
                })
                await session.execute(DROP_EXPIRED, {"tid": tenant_id})
                await session.commit()
        except Exception:
            log.exception("could not save an answer to the cache")

    async def get_metrics(self) -> dict:
        """Counted in Redis, so the numbers cover every ai-service process."""
        stats = await self._rdb.hgetall(STATS_KEY)
        hits, misses = int(stats.get("hits", 0)), int(stats.get("misses", 0))
        total = hits + misses
        return {
            "hits": hits, "misses": misses, "total": total,
            "hit_rate": round(hits / total, 3) if total else 0.0,
        }
