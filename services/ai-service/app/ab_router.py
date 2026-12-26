"""A/B experiment assignment: picks a variant and applies overrides."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .config import PLATFORM_TENANT
from .database import lookup, tenant_session

log = logging.getLogger(__name__)

ACTIVE_EXPERIMENT = text("""
    SELECT experiment_id, traffic_pct, variant_a, variant_b
    FROM ab_experiments
    WHERE tenant_id = :tid AND status = 'active'
    ORDER BY created_at LIMIT 1
""")


async def _active_experiment(db: async_sessionmaker[AsyncSession], tenant_id: int) -> Any:
    async with tenant_session(db, tenant_id) as session:
        return (await session.execute(ACTIVE_EXPERIMENT, {"tid": tenant_id})).first()


async def assign_variant(
    db: async_sessionmaker[AsyncSession], tenant_id: int, request_id: str,
) -> tuple[str | None, str | None, dict]:
    """Return (experiment_id, variant, overrides) for this request.

    Uses a hash of request_id: deterministic per request, not sticky per user.
    Returns (None, None, {}) when there is no active experiment, or Postgres cannot be reached.
    """
    if tenant_id <= PLATFORM_TENANT:
        return None, None, {}

    try:
        row = await lookup(_active_experiment(db, tenant_id))
    except Exception:
        log.exception("experiment lookup failed, continuing without one")
        return None, None, {}
    if not row:
        return None, None, {}

    digest = int(hashlib.md5(request_id.encode()).hexdigest(), 16) % 100
    variant = "A" if digest < row.traffic_pct else "B"
    overrides = row.variant_a if variant == "A" else row.variant_b

    log.info(
        "ab: experiment=%s variant=%s request=%s",
        row.experiment_id, variant, request_id,
    )
    return row.experiment_id, variant, overrides or {}
