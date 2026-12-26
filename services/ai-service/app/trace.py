from __future__ import annotations

import asyncio
import logging
import math
from typing import Any

import orjson
import redis.asyncio as aioredis
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import otel_exporter
from .config import PLATFORM_TENANT, TOKENS_PER_PRICE
from .database import is_unreachable, tenant_session

log = logging.getLogger(__name__)

STREAM_PREFIX = "trace.events:"
MAX_EVENTS_PER_TENANT = 10_000
CONSUMER_GROUP = "trace-persist"
CONSUMER_NAME = "ai-service"
CONSUMER_BATCH = 50
CONSUMER_BLOCK_MS = 2000
UNFINISHED = "0"
NEW = ">"
RETRY_SECONDS = 1
HTTP_OK = 200
DEFAULT_PRICE = "__default__"
CLEAN_UP_SECONDS = 3600

INSERT_TRACE = sa_text(
    "INSERT INTO request_traces "
    "(tenant_id, stream_id, request_id, trace_id, source, provider, model, "
    "status, latency_ms, prompt_tokens, completion_tokens, "
    "cost_micro, fallback, "
    "experiment_id, variant, error_code, cache_hit, is_stream, created_at) "
    "VALUES (:tid, :sid, :rid, :trc, 'ai-service', :provider, :model, "
    ":status, :latency, :ptok, :ctok, "
    ":cost, :fallback, "
    ":eid, :var, :error, :hit, :stream, to_timestamp(:ts)) "
    "ON CONFLICT DO NOTHING"
)
DELETE_OLD = sa_text("DELETE FROM request_traces WHERE created_at < now() - make_interval(days => :days)")


async def _cost_micro(r: aioredis.Redis, event: dict[str, Any]) -> int:
    """What the gateway charges for this request (the same sum as settle.lua)."""
    if event["cache_hit"] or event["status"] != HTTP_OK:
        return 0
    for model in (event["model"], DEFAULT_PRICE):
        price = await r.hmget(f"price:{model}", "in_micro_per_1k", "out_micro_per_1k")
        if price[0] is not None:
            used = event["prompt_tokens"] * int(price[0]) + event["completion_tokens"] * int(price[1] or 0)
            return math.ceil(used / TOKENS_PER_PRICE)
    return 0


async def emit(r: aioredis.Redis, event: dict[str, Any]) -> None:
    """Add the event to the tenant's stream. Run it as a task: it must not hold up the response."""
    try:
        event = {**event, "cost_micro": await _cost_micro(r, event)}
        stream = f"{STREAM_PREFIX}{event['tenant_id']}"
        await r.xadd(stream, {"data": orjson.dumps(event).decode()}, maxlen=MAX_EVENTS_PER_TENANT)
        otel_exporter.emit_span(event)
    except Exception:
        log.exception("failed to emit trace event")


async def _persist_event(db: async_sessionmaker, ev: dict[str, Any]) -> None:
    async with tenant_session(db, ev["tenant_id"]) as session:
        await session.execute(INSERT_TRACE, {
            "tid": ev["tenant_id"],
            "sid": f"{ev.get('request_id', '')}-{ev.get('provider', '')}",
            "rid": ev.get("request_id", ""),
            "trc": ev.get("trace_id", ""),
            "provider": ev.get("provider"),
            "model": ev.get("model"),
            "status": ev.get("status", 200),
            "latency": ev.get("latency_ms", 0),
            "ptok": ev.get("prompt_tokens", 0),
            "ctok": ev.get("completion_tokens", 0),
            "cost": ev.get("cost_micro", 0),
            "fallback": ev.get("fallback", False),
            "eid": ev.get("experiment_id"),
            "var": ev.get("variant"),
            "error": ev.get("error_code") or None,
            "hit": ev.get("cache_hit", False),
            "stream": ev.get("stream", False),
            "ts": ev["ts"],
        })
        await session.commit()


async def _ensure_groups(r: aioredis.Redis, streams: list[str]) -> None:
    for stream in streams:
        try:
            await r.xgroup_create(stream, CONSUMER_GROUP, id="0", mkstream=True)
        except aioredis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise


async def _consume_once(r: aioredis.Redis, db: async_sessionmaker, streams: list[str], position: str) -> bool:
    """Store one batch. False when there was nothing to read."""
    results = await r.xreadgroup(
        CONSUMER_GROUP, CONSUMER_NAME, dict.fromkeys(streams, position),
        count=CONSUMER_BATCH, block=CONSUMER_BLOCK_MS,
    )
    for stream, messages in results:
        for msg_id, fields in messages:
            # The gateway's own events have an "event" field instead and are not stored.
            raw = fields.get(b"data")
            while raw is not None:
                try:
                    await _persist_event(db, orjson.loads(raw))
                except Exception as exc:
                    if is_unreachable(exc):
                        log.warning("trace consumer: waiting for Postgres (%s)", type(exc).__name__)
                        await asyncio.sleep(RETRY_SECONDS)
                        continue
                    log.exception("trace consumer: skipping event %s", msg_id)
                break
            await r.xack(stream, CONSUMER_GROUP, msg_id)
    return any(messages for _, messages in results)


async def run_consumer(r: aioredis.Redis, db: async_sessionmaker) -> None:
    """Background consumer: reads trace events from Redis Streams and persists to Postgres.

    r must return bytes (decode_responses=False).
    """
    log.info("trace consumer started (group=%s)", CONSUMER_GROUP)
    position = UNFINISHED  # what was read before a restart but not stored
    while True:
        try:
            streams = [key.decode() async for key in r.scan_iter(match=f"{STREAM_PREFIX}*", count=100)]
            if not streams:
                await asyncio.sleep(RETRY_SECONDS)
                continue
            await _ensure_groups(r, streams)
            if not await _consume_once(r, db, streams, position):
                position = NEW
        except Exception:
            log.exception("trace consumer error, retrying in %ds", RETRY_SECONDS)
            await asyncio.sleep(RETRY_SECONDS)


async def run_clean_up(db: async_sessionmaker, days: int) -> None:
    """Background task: deletes the traces of all teams that are older than this."""
    while True:
        try:
            async with tenant_session(db, PLATFORM_TENANT) as session:
                deleted = (await session.execute(DELETE_OLD, {"days": days})).rowcount
                await session.commit()
            if deleted:
                log.info("deleted %d traces older than %d days", deleted, days)
        except Exception:
            log.exception("could not delete old traces, next try in an hour")
        await asyncio.sleep(CLEAN_UP_SECONDS)
