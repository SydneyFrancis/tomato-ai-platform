"""A/B experiment assignment: picks a variant and applies overrides."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

log = logging.getLogger(__name__)

ACTIVE_EXPERIMENTS_QUERY = text("""
    SELECT experiment_id, traffic_pct, variant_a, variant_b
    FROM ab_experiments
    WHERE tenant_id = :tid AND status = 'active'
    ORDER BY created_at LIMIT 1
""")


async def assign_variant(
    db_sf: async_sessionmaker[AsyncSession],
    tenant_id: int,
    request_id: str,
) -> tuple[str | None, str | None, dict]:
    """Return (experiment_id, variant, overrides) for this request.

    Uses a hash of request_id for deterministic, sticky assignment.
    Returns (None, None, {}) when no active experiment exists.
    """
    if not db_sf or tenant_id <= 0:
        return None, None, {}

    async with db_sf() as session:
        row = (await session.execute(
            ACTIVE_EXPERIMENTS_QUERY, {"tid": tenant_id},
        )).first()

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
