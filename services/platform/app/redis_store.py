from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any

import redis.asyncio as aioredis

from .tables import PLATFORM, TENANT_SEQUENCE, TENANTS, is_tenant_id, table

# Not tenant-owned: the gateway knows only the key, and learns the tenant from this record.
KEY_PREFIX = "apikey:"
# Not tenant-owned: one price list for the platform.
PRICE_PREFIX = "price:"

# KEYS tenants, tenant_sequence. ARGV name, then hash fields. One step, so a number is never given twice.
CREATE_TENANT = """
local tenant_id = redis.call('INCR', KEYS[2])
redis.call('HSET', KEYS[1], tenant_id, ARGV[1])
redis.call('HSET', 'tenant:' .. tenant_id, 'tenant_id', tenant_id, unpack(ARGV, 2))
redis.call('HSET', 'bud:' .. tenant_id, 'tok_used', 0, 'inr_used_micro', 0)
return tenant_id
"""


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def generate_api_key(tenant_id: int) -> str:
    return f"sk-{tenant_id}-{secrets.token_hex(16)}"


class Store:
    def __init__(self, redis: aioredis.Redis):
        self.r = redis

    async def create_team(
        self, name: str = "", tok_limit: int = 0, inr_limit_micro: int = 0,
        routing_policy: str = "default",
    ) -> dict:
        """Register a team under the next tenant number."""
        tenant_id = await self.r.eval(
            CREATE_TENANT, 2, TENANTS, TENANT_SEQUENCE, name,
            "status", "active",
            "tok_limit", str(tok_limit),
            "inr_limit_micro", str(inr_limit_micro),
            "routing_policy", routing_policy,
            "created_at", str(int(time.time())),
        )
        return await self.get_team(tenant_id)

    async def get_team(self, tenant_id: int) -> dict | None:
        if tenant_id == PLATFORM or not is_tenant_id(tenant_id):
            return None
        data = await self.r.hgetall(table("tenant", tenant_id))
        if not data:
            return None
        budget = await self.r.hgetall(table("bud", tenant_id))
        return {
            "tenant_id": tenant_id,
            "name": await self.r.hget(TENANTS, str(tenant_id)) or "",
            "status": data.get("status", "active"),
            "tok_limit": int(data.get("tok_limit", 0)),
            "inr_limit_micro": int(data.get("inr_limit_micro", 0)),
            "routing_policy": data.get("routing_policy", "default"),
            "tok_used": int(budget.get("tok_used", 0)),
            "inr_used_micro": int(budget.get("inr_used_micro", 0)),
            "created_at": int(data.get("created_at", 0)),
        }

    async def list_teams(self) -> list[dict]:
        tenant_ids = sorted(map(int, await self.r.hkeys(TENANTS)))
        return [t for tenant_id in tenant_ids if (t := await self.get_team(tenant_id))]

    async def update_team(self, tenant_id: int, **fields) -> dict | None:
        key = table("tenant", tenant_id)
        if not await self.r.exists(key):
            return None
        allowed = {"status", "tok_limit", "inr_limit_micro", "routing_policy"}
        mapping = {k: str(v) for k, v in fields.items() if k in allowed}
        if mapping:
            await self.r.hset(key, mapping=mapping)
        return await self.get_team(tenant_id)

    async def set_blocked_topics(self, tenant_id: int, topics: list[str]) -> None:
        key = table("tenant", tenant_id)
        await self.r.hset(key, "blocked_topics", json.dumps(topics))

    async def get_blocked_topics(self, tenant_id: int) -> list[str]:
        raw = await self.r.hget(table("tenant", tenant_id), "blocked_topics")
        return json.loads(raw) if raw else []

    async def reset_budget(self, tenant_id: int) -> dict:
        await self.r.hset(table("bud", tenant_id), mapping={"tok_used": "0", "inr_used_micro": "0"})
        return {"tenant_id": tenant_id, "tok_used": 0, "inr_used_micro": 0}

    async def issue_key(self, tenant_id: int, rpm: int = 60, created_by: str = "") -> dict:
        api_key = generate_api_key(tenant_id)
        key_id = f"key_{secrets.token_hex(8)}"
        hashed = hash_key(api_key)
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.hset(KEY_PREFIX + hashed, mapping={
                "key_id": key_id,
                "tenant_id": str(tenant_id),
                "rpm": str(rpm),
                "status": "active",
                "created_by": created_by,
                "created_at": str(int(time.time())),
            })
            pipe.hset(table("api_keys", tenant_id), key_id, hashed)
            await pipe.execute()
        return {"key_id": key_id, "api_key": api_key, "tenant_id": tenant_id, "rpm": rpm}

    async def list_keys(self, tenant_id: int) -> list[dict]:
        hashes = await self.r.hgetall(table("api_keys", tenant_id))
        keys = []
        for kid, hashed in sorted(hashes.items()):
            data = await self.r.hgetall(KEY_PREFIX + hashed)
            if data:
                keys.append({
                    "key_id": kid,
                    "tenant_id": tenant_id,
                    "rpm": int(data.get("rpm", 0)),
                    "status": data.get("status", ""),
                    "created_by": data.get("created_by", ""),
                    "created_at": int(data.get("created_at", 0)),
                })
        return keys

    async def active_keys_created_by(self, user_id: str) -> list[dict]:
        keys = [k for tid in await self.tenants_in(PLATFORM) for k in await self.list_keys(tid)]
        return [k for k in keys if k["created_by"] == user_id and k["status"] == "active"]

    async def revoke_key(self, tenant_id: int, key_id: str) -> bool:
        hashed = await self.r.hget(table("api_keys", tenant_id), key_id)
        if not hashed:
            return False
        await self.r.hset(KEY_PREFIX + hashed, "status", "revoked")
        return True

    async def set_pricing(self, model: str, in_micro_per_1k: int, out_micro_per_1k: int) -> dict:
        await self.r.hset(PRICE_PREFIX + model, mapping={
            "in_micro_per_1k": str(in_micro_per_1k),
            "out_micro_per_1k": str(out_micro_per_1k),
        })
        return {"model": model, "in_micro_per_1k": in_micro_per_1k, "out_micro_per_1k": out_micro_per_1k}

    async def list_pricing(self) -> list[dict]:
        prices = []
        async for key in self.r.scan_iter(match=PRICE_PREFIX + "*"):
            model = key.removeprefix(PRICE_PREFIX)
            data = await self.r.hgetall(key)
            prices.append({
                "model": model,
                "in_micro_per_1k": int(data.get("in_micro_per_1k", 0)),
                "out_micro_per_1k": int(data.get("out_micro_per_1k", 0)),
            })
        return sorted(prices, key=lambda p: p["model"])

    async def create_prompt(self, tenant_id: int, prompt_id: str, name: str, template: str) -> dict:
        now = int(time.time())
        meta_key = table("prompt", tenant_id, prompt_id)
        await self.r.hset(meta_key, mapping={
            "name": name,
            "active_version": "1",
            "latest_version": "1",
            "created_at": str(now),
        })
        await self.r.hset(f"{meta_key}:v:1", mapping={
            "template": template,
            "created_at": str(now),
        })
        await self.r.sadd(table("prompts", tenant_id), prompt_id)
        return {"prompt_id": prompt_id, "name": name, "version": 1, "active_version": 1, "latest_version": 1}

    async def get_prompt(self, tenant_id: int, prompt_id: str) -> dict | None:
        meta = await self.r.hgetall(table("prompt", tenant_id, prompt_id))
        if not meta:
            return None
        active_v = int(meta.get("active_version", 1))
        latest_v = int(meta.get("latest_version", 1))
        v_data = await self.r.hgetall(table("prompt", tenant_id, prompt_id, "v", active_v))
        return {
            "prompt_id": prompt_id,
            "name": meta.get("name", ""),
            "template": v_data.get("template", ""),
            "active_version": active_v,
            "latest_version": latest_v,
            "version": active_v,
            "created_at": int(meta.get("created_at", 0)),
            "updated_at": int(v_data.get("created_at", 0)),
        }

    async def get_prompt_version(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        meta = await self.r.hgetall(table("prompt", tenant_id, prompt_id))
        if not meta:
            return None
        v_data = await self.r.hgetall(table("prompt", tenant_id, prompt_id, "v", version))
        if not v_data:
            return None
        return {
            "prompt_id": prompt_id,
            "version": version,
            "template": v_data.get("template", ""),
            "created_at": int(v_data.get("created_at", 0)),
        }

    async def list_prompt_versions(self, tenant_id: int, prompt_id: str) -> list[dict]:
        meta = await self.r.hgetall(table("prompt", tenant_id, prompt_id))
        if not meta:
            return []
        latest = int(meta.get("latest_version", 1))
        versions = []
        for v in range(1, latest + 1):
            vd = await self.r.hgetall(table("prompt", tenant_id, prompt_id, "v", v))
            if vd:
                versions.append({
                    "version": v,
                    "template": vd.get("template", ""),
                    "created_at": int(vd.get("created_at", 0)),
                })
        return versions

    async def list_prompts(self, tenant_id: int) -> list[dict]:
        ids = await self.r.smembers(table("prompts", tenant_id))
        prompts = []
        for pid in sorted(ids):
            p = await self.get_prompt(tenant_id, pid)
            if p:
                prompts.append(p)
        return prompts

    async def update_prompt(self, tenant_id: int, prompt_id: str, template: str) -> dict | None:
        meta_key = table("prompt", tenant_id, prompt_id)
        if not await self.r.exists(meta_key):
            return None
        latest = int(await self.r.hget(meta_key, "latest_version") or 1)
        new_v = latest + 1
        now = int(time.time())
        await self.r.hset(f"{meta_key}:v:{new_v}", mapping={
            "template": template,
            "created_at": str(now),
        })
        await self.r.hset(meta_key, mapping={
            "latest_version": str(new_v),
            "active_version": str(new_v),
        })
        return await self.get_prompt(tenant_id, prompt_id)

    async def promote_prompt(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        meta_key = table("prompt", tenant_id, prompt_id)
        if not await self.r.exists(meta_key):
            return None
        latest = int(await self.r.hget(meta_key, "latest_version") or 1)
        if version < 1 or version > latest:
            return None
        v_key = f"{meta_key}:v:{version}"
        if not await self.r.exists(v_key):
            return None
        await self.r.hset(meta_key, "active_version", str(version))
        return await self.get_prompt(tenant_id, prompt_id)

    async def render_prompt(self, tenant_id: int, prompt_id: str, variables: dict, version: int | None = None) -> str | None:
        meta = await self.r.hgetall(table("prompt", tenant_id, prompt_id))
        if not meta:
            return None
        v = version if version is not None else int(meta.get("active_version", 1))
        v_data = await self.r.hgetall(table("prompt", tenant_id, prompt_id, "v", v))
        if not v_data:
            return None
        template = v_data.get("template", "")
        for key, val in variables.items():
            template = template.replace("{{" + key + "}}", str(val))
        return template

    # --- Eval datasets ---

    async def create_dataset(self, tenant_id: int, dataset_id: str, name: str, prompt_id: str, cases: list[dict]) -> dict:
        now = int(time.time())
        ds_key = table("dataset", tenant_id, dataset_id)
        await self.r.hset(ds_key, mapping={
            "name": name,
            "prompt_id": prompt_id,
            "created_at": str(now),
            "case_count": str(len(cases)),
        })
        if cases:
            await self.r.delete(f"{ds_key}:cases")
            await self.r.rpush(f"{ds_key}:cases", *[json.dumps(c) for c in cases])
        await self.r.sadd(table("datasets", tenant_id), dataset_id)
        return {"dataset_id": dataset_id, "name": name, "prompt_id": prompt_id, "case_count": len(cases)}

    async def get_dataset(self, tenant_id: int, dataset_id: str) -> dict | None:
        data = await self.r.hgetall(table("dataset", tenant_id, dataset_id))
        if not data:
            return None
        cases_raw = await self.r.lrange(table("dataset", tenant_id, dataset_id, "cases"), 0, -1)
        cases = [json.loads(c) for c in cases_raw]
        return {
            "dataset_id": dataset_id,
            "name": data.get("name", ""),
            "prompt_id": data.get("prompt_id", ""),
            "case_count": len(cases),
            "cases": cases,
            "created_at": int(data.get("created_at", 0)),
        }

    async def list_datasets(self, tenant_id: int) -> list[dict]:
        ids = await self.r.smembers(table("datasets", tenant_id))
        datasets = []
        for did in sorted(ids):
            data = await self.r.hgetall(table("dataset", tenant_id, did))
            if data:
                datasets.append({
                    "dataset_id": did,
                    "name": data.get("name", ""),
                    "prompt_id": data.get("prompt_id", ""),
                    "case_count": int(data.get("case_count", 0)),
                    "created_at": int(data.get("created_at", 0)),
                })
        return datasets

    # --- Eval runs ---

    async def create_eval_run(self, tenant_id: int, run_id: str, prompt_id: str, dataset_id: str,
                              versions: list[int], models: list[str]) -> dict:
        now = int(time.time())
        run_key = table("eval_run", tenant_id, run_id)
        await self.r.hset(run_key, mapping={
            "prompt_id": prompt_id,
            "dataset_id": dataset_id,
            "versions": json.dumps(versions),
            "models": json.dumps(models),
            "status": "running",
            "created_at": str(now),
            "finished_at": "0",
        })
        await self.r.zadd(table("eval_runs", tenant_id), {run_id: now})
        return {
            "run_id": run_id, "prompt_id": prompt_id, "dataset_id": dataset_id,
            "versions": versions, "models": models, "status": "running",
        }

    async def append_eval_result(self, tenant_id: int, run_id: str, result: dict) -> None:
        await self.r.rpush(table("eval_run", tenant_id, run_id, "results"), json.dumps(result))

    async def finish_eval_run(self, tenant_id: int, run_id: str, status: str = "completed") -> None:
        run_key = table("eval_run", tenant_id, run_id)
        await self.r.hset(run_key, mapping={
            "status": status,
            "finished_at": str(int(time.time())),
        })

    async def get_eval_run(self, tenant_id: int, run_id: str) -> dict | None:
        data = await self.r.hgetall(table("eval_run", tenant_id, run_id))
        if not data:
            return None
        results_raw = await self.r.lrange(table("eval_run", tenant_id, run_id, "results"), 0, -1)
        results = [json.loads(r) for r in results_raw]
        return {
            "run_id": run_id,
            "prompt_id": data.get("prompt_id", ""),
            "dataset_id": data.get("dataset_id", ""),
            "versions": json.loads(data.get("versions", "[]")),
            "models": json.loads(data.get("models", "[]")),
            "status": data.get("status", ""),
            "created_at": int(data.get("created_at", 0)),
            "finished_at": int(data.get("finished_at", 0)),
            "results": results,
        }

    async def list_eval_runs(self, tenant_id: int) -> list[dict]:
        run_ids = await self.r.zrevrange(table("eval_runs", tenant_id), 0, 49)
        runs = []
        for rid in run_ids:
            data = await self.r.hgetall(table("eval_run", tenant_id, rid))
            if data:
                runs.append({
                    "run_id": rid,
                    "prompt_id": data.get("prompt_id", ""),
                    "dataset_id": data.get("dataset_id", ""),
                    "versions": json.loads(data.get("versions", "[]")),
                    "models": json.loads(data.get("models", "[]")),
                    "status": data.get("status", ""),
                    "created_at": int(data.get("created_at", 0)),
                })
        return runs

    async def tenants_in(self, tenant_id: int) -> list[int]:
        """The tenants a session covers: its own, or for PLATFORM all of them."""
        if tenant_id != PLATFORM:
            return [tenant_id]
        return [PLATFORM, *sorted(map(int, await self.r.hkeys(TENANTS)))]

    async def _trace_events(self, tenant_id: int, count: int | None = None, since_ms: int = 0) -> list[tuple[str, dict]]:
        """Newest first, across the tenants this session covers."""
        async with self.r.pipeline(transaction=False) as pipe:
            for tid in await self.tenants_in(tenant_id):
                pipe.xrevrange(table("trace.events", tid), min=since_ms or "-", count=count)
            streams = await pipe.execute()
        events = []
        for entry_id, fields in (entry for stream in streams for entry in stream):
            try:
                events.append((entry_id, json.loads(fields.get("data") or fields.get("event") or "")))
            except (json.JSONDecodeError, TypeError):
                continue
        events.sort(key=lambda e: tuple(map(int, e[0].split("-"))), reverse=True)
        return events[:count]

    async def read_traces(self, tenant_id: int, count: int = 50) -> list[dict]:
        return [{**ev, "_id": entry_id} for entry_id, ev in await self._trace_events(tenant_id, count)]

    async def dashboard_stats(self, tenant_id: int) -> dict:
        tenants = [t for tid in await self.tenants_in(tenant_id) if (t := await self.get_team(tid))]
        async with self.r.pipeline(transaction=False) as pipe:
            for tid in await self.tenants_in(tenant_id):
                pipe.xlen(table("trace.events", tid))
            trace_counts = await pipe.execute()
        return {
            "total_teams": len(tenants),
            "active_teams": sum(t["status"] == "active" for t in tenants),
            "total_tokens_used": sum(t["tok_used"] for t in tenants),
            "total_inr_used_micro": sum(t["inr_used_micro"] for t in tenants),
            "trace_events": sum(trace_counts),
        }

    async def dashboard_analytics(self, tenant_id: int, window_seconds: int = 3600) -> dict:
        since_ms = int((time.time() - window_seconds) * 1000)
        events = await self._trace_events(tenant_id, since_ms=since_ms)

        latencies: list[float] = []
        total = 0
        errors = 0
        per_team: dict[int, dict] = {}
        per_provider: dict[str, dict] = {}
        per_model: dict[str, int] = {}
        time_buckets: dict[int, dict] = {}

        for entry_id, ev in events:
            if "latency_ms" not in ev:
                continue

            total += 1
            status = int(ev.get("status", 0))
            lat = float(ev.get("latency_ms", 0))
            team = ev.get("tenant_id", PLATFORM)
            provider = ev.get("provider", "unknown")
            model = ev.get("model", "unknown")
            try:
                ts = float(ev.get("ts", 0))
            except (ValueError, TypeError):
                ts = int(entry_id.split("-")[0]) / 1000.0
            prompt_tok = int(ev.get("prompt_tokens", 0))
            comp_tok = int(ev.get("completion_tokens", 0))

            latencies.append(lat)
            if status >= 400:
                errors += 1

            t = per_team.setdefault(team, {"requests": 0, "errors": 0, "tokens": 0, "latencies": []})
            t["requests"] += 1
            t["tokens"] += prompt_tok + comp_tok
            t["latencies"].append(lat)
            if status >= 400:
                t["errors"] += 1

            p = per_provider.setdefault(provider, {"requests": 0, "errors": 0, "latencies": []})
            p["requests"] += 1
            p["latencies"].append(lat)
            if status >= 400:
                p["errors"] += 1

            per_model[model] = per_model.get(model, 0) + 1

            bucket = int(ts // 60) * 60
            b = time_buckets.setdefault(bucket, {"requests": 0, "errors": 0, "latencies": []})
            b["requests"] += 1
            b["latencies"].append(lat)
            if status >= 400:
                b["errors"] += 1

        def percentile(arr: list[float], p: float) -> float:
            if not arr:
                return 0.0
            s = sorted(arr)
            idx = int(len(s) * p / 100)
            return s[min(idx, len(s) - 1)]

        def summarize_latencies(arr: list[float]) -> dict:
            return {"p50": round(percentile(arr, 50), 1), "p95": round(percentile(arr, 95), 1), "p99": round(percentile(arr, 99), 1)}

        team_summary = {}
        for tid, t in per_team.items():
            team_summary[tid] = {
                "requests": t["requests"],
                "errors": t["errors"],
                "error_rate": round(t["errors"] / t["requests"] * 100, 1) if t["requests"] else 0,
                "tokens": t["tokens"],
                "latency": summarize_latencies(t["latencies"]),
            }

        provider_summary = {}
        for pid, p in per_provider.items():
            provider_summary[pid] = {
                "requests": p["requests"],
                "errors": p["errors"],
                "error_rate": round(p["errors"] / p["requests"] * 100, 1) if p["requests"] else 0,
                "latency": summarize_latencies(p["latencies"]),
            }

        timeline = []
        for bucket_ts in sorted(time_buckets.keys()):
            b = time_buckets[bucket_ts]
            timeline.append({
                "ts": bucket_ts,
                "requests": b["requests"],
                "errors": b["errors"],
                "p50": round(percentile(b["latencies"], 50), 1),
                "p95": round(percentile(b["latencies"], 95), 1),
            })

        return {
            "window_seconds": window_seconds,
            "total_requests": total,
            "total_errors": errors,
            "error_rate": round(errors / total * 100, 1) if total else 0,
            "latency": summarize_latencies(latencies),
            "by_team": team_summary,
            "by_provider": provider_summary,
            "by_model": per_model,
            "timeline": timeline,
        }
