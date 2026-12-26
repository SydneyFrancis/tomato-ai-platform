"""Background worker that reads one Redis stream."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import redis.asyncio as aioredis

log = logging.getLogger(__name__)

CONSUMER_GROUP = "platform"
CONSUMER_NAME = "platform-0"
READ_COUNT = 50
READ_BLOCK_MS = 2000
RETRY_SECONDS = 5
UNFINISHED = "0"
NEW = ">"


async def run_stream_worker(rdb: aioredis.Redis, stream: str, process: Callable[[dict], Awaitable[None]]) -> None:
    """Hand every entry of the stream to process until the task is cancelled.

    Entries that were read before a restart but not finished come first.
    """
    try:
        await rdb.xgroup_create(stream, CONSUMER_GROUP, id="0", mkstream=True)
    except aioredis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    log.info("worker started, listening on %s", stream)
    position = UNFINISHED
    while True:
        try:
            streams = await rdb.xreadgroup(
                CONSUMER_GROUP, CONSUMER_NAME, {stream: position}, count=READ_COUNT, block=READ_BLOCK_MS,
            )
        except Exception:
            log.exception("%s: read error, backing off", stream)
            await asyncio.sleep(RETRY_SECONDS)
            continue

        entries = streams[0][1] if streams else []
        if not entries:
            position = NEW
        for entry_id, fields in entries:
            try:
                await process(fields)
            except Exception:
                log.exception("%s: failed processing %s", stream, entry_id)
            await rdb.xack(stream, CONSUMER_GROUP, entry_id)
