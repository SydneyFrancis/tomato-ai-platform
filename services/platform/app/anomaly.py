"""Cost anomaly detection.

Tracks per-team hourly spend in Redis sorted sets.  On each budget
settlement, compares the last hour's spend against the rolling 24h average.
If the ratio exceeds ANOMALY_SPIKE_RATIO, emits to the ``budget.anomalies``
Redis stream so the alert worker can notify team owners.
"""
from __future__ import annotations

import logging
import time

import redis.asyncio as aioredis

from .config import (
    ANOMALY_SPEND_KEY_PREFIX,
    ANOMALY_SPIKE_RATIO,
    ANOMALY_STREAM,
    ANOMALY_WINDOW_HOURS,
)

log = logging.getLogger(__name__)


async def record_spend(
    rdb: aioredis.Redis,
    tenant_id: int,
    cost_micro: int,
) -> dict | None:
    now = time.time()
    key = f"{ANOMALY_SPEND_KEY_PREFIX}{tenant_id}"

    await rdb.zadd(key, {f"{now}:{cost_micro}": now})

    cutoff = now - ANOMALY_WINDOW_HOURS * 3600
    await rdb.zremrangebyscore(key, "-inf", cutoff)

    await rdb.expire(key, ANOMALY_WINDOW_HOURS * 3600 + 300)

    entries = await rdb.zrangebyscore(key, cutoff, "+inf", withscores=True)
    if len(entries) < 2:
        return None

    total_spend = 0
    hour_spend = 0
    hour_cutoff = now - 3600

    for member, _score in entries:
        member_str = member if isinstance(member, str) else member.decode()
        parts = member_str.split(":", 1)
        if len(parts) != 2:
            continue
        try:
            ts = float(parts[0])
            cost = int(parts[1])
        except (ValueError, TypeError):
            continue
        total_spend += cost
        if ts >= hour_cutoff:
            hour_spend += cost

    hours_covered = min((now - cutoff) / 3600, ANOMALY_WINDOW_HOURS)
    if hours_covered < 1:
        return None
    avg_hourly = total_spend / hours_covered

    if avg_hourly <= 0 or hour_spend <= 0:
        return None

    ratio = hour_spend / avg_hourly
    if ratio >= ANOMALY_SPIKE_RATIO:
        anomaly = {
            "tenant_id": str(tenant_id),
            "hour_spend_micro": str(hour_spend),
            "avg_hourly_micro": str(int(avg_hourly)),
            "ratio": f"{ratio:.1f}",
            "ts": str(int(now)),
        }
        try:
            await rdb.xadd(ANOMALY_STREAM, anomaly, maxlen=1000)
        except Exception:
            log.exception("failed to emit anomaly event")
        log.warning(
            "cost anomaly: tenant %d spent %d micro in last hour (%.1fx avg)",
            tenant_id, hour_spend, ratio,
        )
        return anomaly
    return None
