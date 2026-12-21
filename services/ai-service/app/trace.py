from __future__ import annotations

import json
import logging
import time
from typing import Any

import redis.asyncio as aioredis

log = logging.getLogger(__name__)

STREAM_KEY = "trace.events"


async def emit(r: aioredis.Redis, event: dict[str, Any]) -> None:
    event.setdefault("ts", time.time())
    try:
        await r.xadd(STREAM_KEY, {"data": json.dumps(event)}, maxlen=100_000)
    except Exception:
        log.exception("failed to emit trace event")
