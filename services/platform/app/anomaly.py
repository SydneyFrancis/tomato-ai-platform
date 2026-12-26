"""Cost anomaly detection.

Tracks per-team spend in Redis sorted sets. Each charge compares the last
hour's spend against the average hour of the last 24.
If the ratio exceeds ANOMALY_SPIKE_RATIO, emits to the ``budget.anomalies``
Redis stream so the alert worker can notify team owners.
"""
from __future__ import annotations

import logging
import secrets
import time

import redis.asyncio as aioredis

from .config import (
    ANOMALY_SPEND_KEY_PREFIX,
    ANOMALY_SPIKE_RATIO,
    ANOMALY_STREAM,
    ANOMALY_WINDOW_HOURS,
)

log = logging.getLogger(__name__)

HOUR = 3600
EXPIRY_MARGIN_SECONDS = 300
ANOMALY_STREAM_LENGTH = 1000


async def record_spend(rdb: aioredis.Redis, tenant_id: int, cost_micro: int) -> None:
    if cost_micro <= 0:
        return
    now = time.time()
    window_start = now - ANOMALY_WINDOW_HOURS * HOUR
    key = f"{ANOMALY_SPEND_KEY_PREFIX}{tenant_id}"
    await rdb.zadd(key, {f"{now}:{cost_micro}:{secrets.token_hex(4)}": now})
    await rdb.zremrangebyscore(key, "-inf", window_start)
    await rdb.expire(key, ANOMALY_WINDOW_HOURS * HOUR + EXPIRY_MARGIN_SECONDS)

    entries = await rdb.zrange(key, 0, -1, withscores=True)
    if len(entries) < 2:
        return
    spends = [(at, int(member.split(":")[1])) for member, at in entries]
    avg_hourly = sum(cost for _, cost in spends) / ANOMALY_WINDOW_HOURS
    hour_spend = sum(cost for at, cost in spends if at >= now - HOUR)
    if hour_spend < avg_hourly * ANOMALY_SPIKE_RATIO:
        return

    ratio = hour_spend / avg_hourly
    log.warning("cost anomaly: tenant %d spent %d micro in last hour (%.1fx avg)", tenant_id, hour_spend, ratio)
    try:
        await rdb.xadd(ANOMALY_STREAM, {
            "tenant_id": str(tenant_id),
            "hour_spend_micro": str(hour_spend),
            "avg_hourly_micro": str(int(avg_hourly)),
            "ratio": f"{ratio:.1f}",
            "ts": str(int(now)),
        }, maxlen=ANOMALY_STREAM_LENGTH)
    except Exception:
        log.exception("failed to emit anomaly event")
