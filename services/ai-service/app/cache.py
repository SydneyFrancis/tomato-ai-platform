"""Semantic cache backed by pgvector in Postgres.

context_hash covers everything that must match exactly: model, system prompt, and
earlier messages.  Only the wording of the last message is compared by meaning via
the embedding vector.  This keeps the vector search space small (one context of one
tenant) so an exact scan is fast and misses nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging

import numpy as np
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import async_sessionmaker

from .config import CACHE_TTL_SECONDS

log = logging.getLogger(__name__)

EMBED_DIM = 256


def _context_hash(model: str, messages: list[dict]) -> str:
    parts = [model.lower()]
    for m in messages[:-1]:
        content = m.get("content", "")
        if isinstance(content, str):
            content = " ".join(content.lower().split())
        parts.append(f"{m.get('role', '')}:{content}")
    if messages:
        parts.append(f"{messages[-1].get('role', '')}:")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _text_hash(messages: list[dict]) -> str:
    if not messages:
        return hashlib.sha256(b"").hexdigest()
    content = messages[-1].get("content", "")
    if isinstance(content, str):
        content = " ".join(content.lower().split())
    return hashlib.sha256(content.encode()).hexdigest()


def _last_message_text(messages: list[dict]) -> str:
    if not messages:
        return ""
    content = messages[-1].get("content", "")
    if isinstance(content, str):
        return " ".join(content.lower().split())
    return ""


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


def _vec_literal(vec: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


class SemanticCache:
    def __init__(
        self,
        db: async_sessionmaker,
        ttl: int = CACHE_TTL_SECONDS,
        threshold: float = 0.85,
    ):
        self._db = db
        self._ttl = ttl
        self._threshold = threshold
        self._hits = 0
        self._misses = 0

    async def get(
        self, model: str, messages: list[dict], tenant_id: int,
    ) -> dict | None:
        ctx = _context_hash(model, messages)
        vec_lit = _vec_literal(_embed(_last_message_text(messages)))

        async with self._db() as session:
            await session.execute(
                sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
                {"tid": str(tenant_id)},
            )
            row = await session.execute(
                sa_text(
                    "SELECT response, 1 - (embedding <=> CAST(:vec AS vector)) AS score "
                    "FROM cache_entries "
                    "WHERE tenant_id = :tid AND context_hash = :ctx "
                    "AND expires_at > now() "
                    "ORDER BY embedding <=> CAST(:vec AS vector) LIMIT 1"
                ),
                {"tid": tenant_id, "ctx": ctx, "vec": vec_lit},
            )
            result = row.first()

        if result is not None and result.score >= self._threshold:
            self._hits += 1
            log.info("cache hit (score=%.3f, tenant=%s)", result.score, tenant_id)
            return result.response

        self._misses += 1
        return None

    async def put(
        self,
        model: str,
        messages: list[dict],
        response: dict,
        tenant_id: int,
    ) -> None:
        ctx = _context_hash(model, messages)
        txt = _text_hash(messages)
        vec_lit = _vec_literal(_embed(_last_message_text(messages)))

        async with self._db() as session:
            await session.execute(
                sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
                {"tid": str(tenant_id)},
            )
            await session.execute(
                sa_text(
                    "INSERT INTO cache_entries "
                    "(tenant_id, context_hash, text_hash, embedding, response, expires_at) "
                    "VALUES (:tid, :ctx, :txt, CAST(:vec AS vector), CAST(:resp AS jsonb), "
                    "now() + make_interval(secs => :ttl)) "
                    "ON CONFLICT (tenant_id, context_hash, text_hash) "
                    "DO UPDATE SET response = EXCLUDED.response, "
                    "expires_at = EXCLUDED.expires_at"
                ),
                {"tid": tenant_id, "ctx": ctx, "txt": txt,
                 "vec": vec_lit, "resp": json.dumps(response), "ttl": self._ttl},
            )
            await session.execute(
                sa_text("DELETE FROM cache_entries WHERE tenant_id = :tid AND expires_at < now()"),
                {"tid": tenant_id},
            )
            await session.commit()

    async def get_metrics(self) -> dict:
        total = self._hits + self._misses
        return {
            "hits": self._hits,
            "misses": self._misses,
            "total": total,
            "hit_rate": round(self._hits / total, 3) if total > 0 else 0.0,
        }
