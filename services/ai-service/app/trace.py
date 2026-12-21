from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

try:
    import orjson
    def _dumps(obj: dict) -> str:
        return orjson.dumps(obj).decode()
except ImportError:
    import json
    _dumps = json.dumps

import redis.asyncio as aioredis

log = logging.getLogger(__name__)

STREAM_KEY = "trace.events"


async def _do_emit(r: aioredis.Redis, event: dict[str, Any]) -> None:
    try:
        await r.xadd(STREAM_KEY, {"data": _dumps(event)}, maxlen=100_000)
    except Exception:
        log.exception("failed to emit trace event")


def emit_bg(r: aioredis.Redis, event: dict[str, Any]) -> None:
    """Fire-and-forget trace emit — does not block the response path."""
    event.setdefault("ts", time.time())
    asyncio.get_event_loop().create_task(_do_emit(r, event))


async def emit(r: aioredis.Redis, event: dict[str, Any]) -> None:
    """Awaited trace emit — use only where you need confirmation."""
    event.setdefault("ts", time.time())
    await _do_emit(r, event)
