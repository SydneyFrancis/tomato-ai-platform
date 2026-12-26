from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

try:
    import orjson
    def _dumps(obj: dict) -> str:
        return orjson.dumps(obj).decode()
    _loads = orjson.loads
except ImportError:
    import json
    _dumps = json.dumps
    _loads = json.loads

import redis.asyncio as aioredis
from sqlalchemy import text as sa_text

from . import otel_exporter
from .config import PLATFORM_TENANT

log = logging.getLogger(__name__)

STREAM_PREFIX = "trace.events:"
MAX_EVENTS_PER_TENANT = 10_000
CONSUMER_GROUP = "trace-persist"
CONSUMER_NAME = "ai-service"
CONSUMER_BATCH = 50
CONSUMER_BLOCK_MS = 2000


async def _do_emit(r: aioredis.Redis, event: dict[str, Any]) -> None:
    try:
        stream = f"{STREAM_PREFIX}{event.get('tenant_id', PLATFORM_TENANT)}"
        await r.xadd(stream, {"data": _dumps(event)}, maxlen=MAX_EVENTS_PER_TENANT)
        otel_exporter.emit_span(event)
    except Exception:
        log.exception("failed to emit trace event")


def emit_bg(r: aioredis.Redis, event: dict[str, Any]) -> None:
    """Fire-and-forget trace emit — does not block the response path."""
    event.setdefault("ts", time.time())
    asyncio.get_event_loop().create_task(_do_emit(r, event))


async def _persist_event(db_sf: Any, ev: dict[str, Any]) -> None:
    async with db_sf() as session:
        await session.execute(
            sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
            {"tid": str(ev["tenant_id"])},
        )
        await session.execute(
            sa_text(
                "INSERT INTO request_traces "
                "(tenant_id, stream_id, request_id, trace_id, source, provider, model, "
                "status, latency_ms, prompt_tokens, completion_tokens, "
                "experiment_id, variant, created_at) "
                "VALUES (:tid, :sid, :rid, :trc, 'ai-service', :provider, :model, "
                ":status, :latency, :ptok, :ctok, :eid, :var, now()) "
                "ON CONFLICT DO NOTHING"
            ),
            {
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
                "eid": ev.get("experiment_id"),
                "var": ev.get("variant"),
            },
        )
        await session.commit()


async def _ensure_groups(r: aioredis.Redis, streams: list[str]) -> None:
    for stream in streams:
        try:
            await r.xgroup_create(stream, CONSUMER_GROUP, id="0", mkstream=True)
        except aioredis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise


async def _consume_once(r: aioredis.Redis, db_sf: Any, streams: dict[str, str]) -> int:
    results = await r.xreadgroup(
        CONSUMER_GROUP, CONSUMER_NAME, streams,
        count=CONSUMER_BATCH, block=CONSUMER_BLOCK_MS,
    )
    persisted = 0
    for stream_name, messages in results:
        for msg_id, fields in messages:
            try:
                raw = fields.get(b"data") or fields.get("data")
                if raw is None:
                    await r.xack(stream_name, CONSUMER_GROUP, msg_id)
                    continue
                ev = _loads(raw if isinstance(raw, (bytes, bytearray)) else raw.encode())
                await _persist_event(db_sf, ev)
                persisted += 1
            except Exception:
                log.exception("trace consumer: failed to persist event %s", msg_id)
            await r.xack(stream_name, CONSUMER_GROUP, msg_id)
    return persisted


async def run_consumer(r: aioredis.Redis, db_sf: Any) -> None:
    """Background consumer: reads trace events from Redis Streams and persists to Postgres."""
    log.info("trace consumer started (group=%s)", CONSUMER_GROUP)
    while True:
        try:
            keys = []
            cursor = b"0"
            while True:
                cursor, found = await r.scan(cursor, match=f"{STREAM_PREFIX}*", count=100)
                keys.extend(found)
                if cursor == b"0" or cursor == 0:
                    break
            if not keys:
                await asyncio.sleep(1)
                continue
            stream_names = [k.decode() if isinstance(k, bytes) else k for k in keys]
            await _ensure_groups(r, stream_names)
            streams = {s: ">" for s in stream_names}
            await _consume_once(r, db_sf, streams)
        except asyncio.CancelledError:
            log.info("trace consumer stopping")
            return
        except Exception:
            log.exception("trace consumer error, retrying in 1s")
            await asyncio.sleep(1)


