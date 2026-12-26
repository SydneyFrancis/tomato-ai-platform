"""Copies every charge from Redis to Postgres.

The gateway charges a team in Redis, because it must be fast, and reports the charge on the
``usage.events`` stream. This worker saves it to usage_events, where a trigger adds up the
totals, and passes the cost on to the spike detection.
"""

from __future__ import annotations

import asyncio
import logging

import redis.asyncio as aioredis

from .anomaly import record_spend
from .config import USAGE_STREAM
from .database import is_unreachable
from .stores import TeamStore
from .streams import RETRY_SECONDS, run_stream_worker

log = logging.getLogger(__name__)

CHARGE = "charge"


async def run_usage_worker(rdb: aioredis.Redis, teams: TeamStore) -> None:
    async def process(fields: dict) -> None:
        tenant_id, cost_micro = int(fields["tenant_id"]), int(fields["cost_micro"])
        while True:
            try:
                is_new = await teams.record_usage(
                    tenant_id, CHARGE, fields["request_id"], tokens=int(fields["tokens"]), cost_micro=cost_micro,
                    key_id=fields["key_id"], model=fields["model"],
                )
                break
            except Exception as exc:
                if not is_unreachable(exc):
                    raise  # it can never be saved, so the worker logs it and moves on
                log.warning("waiting for Postgres to save a charge (%s)", type(exc).__name__)
                await asyncio.sleep(RETRY_SECONDS)
        if is_new:
            await record_spend(rdb, tenant_id, cost_micro)

    await run_stream_worker(rdb, USAGE_STREAM, process)
