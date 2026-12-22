"""Move data written before 2026-12-23 to numbered tenants.

    python -m app.migrate_tenants

Stop the gateway, ai-service and platform first. Every team gets a tenant
number, and its old name is kept only as a label in the tenants table. Prompts, datasets and eval runs had no owner, so they go to the
platform's own space ("All teams" in the portal).

Everything is read first and written in one transaction, so it either happens
completely or not at all, and running it again does nothing.
"""

import asyncio
import json

import redis.asyncio as aioredis

from .config import Settings
from .tables import PLATFORM, TENANT_SEQUENCE, TENANTS, table

OLD_TEAMS = "teams"
OLD_TRACES = "trace.events"
OLD_REFUND_LOG = "refund:log"
OLD_REFUND_PROCESSED = "refund:processed"
OLD_COUNTERS = ("cache_metrics:hits", "cache_metrics:misses")
# Old index -> record name.
SHARED_SETS = {"prompts": "prompt", "datasets": "dataset"}
OLD_EVAL_RUNS = "eval_runs"


async def migrate(r: aioredis.Redis) -> dict[str, int]:
    teams = sorted(await r.smembers(OLD_TEAMS))
    if not await r.exists(OLD_TEAMS, OLD_TRACES, OLD_REFUND_LOG, OLD_EVAL_RUNS, *SHARED_SETS):
        return {}
    last = int(await r.get(TENANT_SEQUENCE) or 0)
    numbers = {team: last + n for n, team in enumerate(teams, start=1)}

    def numbered(record: dict) -> dict:
        """The record with its team name replaced by the tenant number."""
        name = record.pop("team_id", None)
        return {**record, "tenant_id": numbers.get(name, PLATFORM)}

    moved = {"tenants": len(teams), "keys": 0, "shared records": 0, "traces": 0, "refunds": 0}
    async with r.pipeline(transaction=True) as pipe:
        # Before anything is written: a team named "7" has the same bud: key as tenant number 7.
        # Cached answers are rebuilt by use.
        for team in teams:
            pipe.delete(f"team:{team}", f"bud:{team}", f"team_keys:{team}", f"sem_cache:{team}")
        for team in teams:
            moved["keys"] += await _move_team(r, pipe, team, numbers[team])
        for index, name in SHARED_SETS.items():
            ids = await r.smembers(index)
            moved["shared records"] += len(ids)
            for record_id in ids:
                await _move_shared(r, pipe, name, record_id)
            if ids:
                pipe.sadd(table(index, PLATFORM), *ids)
            pipe.delete(index)
        runs = dict(await r.zrange(OLD_EVAL_RUNS, 0, -1, withscores=True))
        moved["shared records"] += len(runs)
        for run_id in runs:
            await _move_shared(r, pipe, "eval_run", run_id)
        if runs:
            pipe.zadd(table(OLD_EVAL_RUNS, PLATFORM), runs)
        pipe.delete(OLD_EVAL_RUNS)
        moved["traces"] = await _move_traces(r, pipe, numbered)
        for entry in await r.lrange(OLD_REFUND_LOG, 0, -1):
            record = numbered(json.loads(entry))
            # Older than anything already there, so it goes to the end.
            pipe.rpush(table("refund.log", record["tenant_id"]), json.dumps(record))
            moved["refunds"] += 1
        pipe.delete(OLD_TEAMS, OLD_TRACES, OLD_REFUND_LOG, OLD_REFUND_PROCESSED, *OLD_COUNTERS)
        pipe.set(TENANT_SEQUENCE, last + len(teams))
        await pipe.execute()
    return moved


async def _move_team(r: aioredis.Redis, pipe, team: str, tenant_id: int) -> int:
    pipe.hset(TENANTS, str(tenant_id), team)
    pipe.hset(table("tenant", tenant_id), mapping={**await r.hgetall(f"team:{team}"), "tenant_id": str(tenant_id)})
    pipe.hset(table("bud", tenant_id), mapping={"tok_used": "0", "inr_used_micro": "0", **await r.hgetall(f"bud:{team}")})
    keys = 0
    for key_id in await r.smembers(f"team_keys:{team}"):
        hashed = await r.get(f"keymap:{key_id}")
        if hashed:
            pipe.hset(table("api_keys", tenant_id), key_id, hashed)
            pipe.hset(f"apikey:{hashed}", "tenant_id", str(tenant_id))
            pipe.hdel(f"apikey:{hashed}", "team_id")
            keys += 1
        pipe.delete(f"keymap:{key_id}")
    return keys


async def _move_shared(r: aioredis.Redis, pipe, name: str, record_id: str) -> None:
    """Rename a record and its sub-keys, leaving anything already in the new layout alone."""
    old = f"{name}:{record_id}"
    sub_keys = {"prompt": [], "dataset": ["cases"], "eval_run": ["results"]}[name]
    if name == "prompt":
        latest = int(await r.hget(old, "latest_version") or 0)
        sub_keys = [f"v:{n}" for n in range(1, latest + 1)]
    for suffix in ("", *(f":{s}" for s in sub_keys)):
        if await r.exists(old + suffix):
            pipe.renamenx(old + suffix, table(name, PLATFORM, record_id) + suffix)


async def _move_traces(r: aioredis.Redis, pipe, numbered) -> int:
    """Rebuild each tenant's stream in id order, because Redis only appends newer ids."""
    old = await r.xrange(OLD_TRACES)
    processed = await r.smembers(OLD_REFUND_PROCESSED)
    streams: dict[int, dict[tuple[int, int], dict]] = {}
    for entry_id, fields in old:
        field = "data" if "data" in fields else "event"
        event = numbered(json.loads(fields.get(field) or "{}"))
        tenant_id = event["tenant_id"]
        if tenant_id not in streams:
            newer = await r.xrange(table(OLD_TRACES, tenant_id))
            streams[tenant_id] = {_id_parts(i): f for i, f in newer}
        ms, seq = _id_parts(entry_id)
        while (ms, seq) in streams[tenant_id]:  # an old and a new event from the same millisecond
            seq += 1
        streams[tenant_id][ms, seq] = {field: json.dumps(event)}
        if entry_id in processed:
            pipe.sadd(table("refund.processed", tenant_id), f"{ms}-{seq}")
    for tenant_id, entries in streams.items():
        key = table(OLD_TRACES, tenant_id)
        pipe.delete(key)
        for ms, seq in sorted(entries):
            pipe.xadd(key, entries[ms, seq], id=f"{ms}-{seq}")
    return len(old)


def _id_parts(entry_id: str) -> tuple[int, int]:
    ms, seq = entry_id.split("-")
    return int(ms), int(seq)


async def main() -> None:
    redis = aioredis.from_url(Settings().redis_url, decode_responses=True)
    try:
        moved = await migrate(redis)
    finally:
        await redis.aclose()
    print("Moved: " + ", ".join(f"{n} {what}" for what, n in moved.items()) if moved else "Nothing to migrate")


if __name__ == "__main__":
    asyncio.run(main())
