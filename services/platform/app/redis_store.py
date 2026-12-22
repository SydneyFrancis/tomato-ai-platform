from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any

import redis.asyncio as aioredis

KEY_PREFIX = "apikey:"
TEAM_PREFIX = "team:"
BUDGET_PREFIX = "bud:"
PRICE_PREFIX = "price:"
PROMPT_PREFIX = "prompt:"
TEAM_KEYS_PREFIX = "team_keys:"
KEYMAP_PREFIX = "keymap:"
DATASET_PREFIX = "dataset:"
EVAL_RUN_PREFIX = "eval_run:"
TEAMS_INDEX = "teams"
PROMPTS_INDEX = "prompts"
DATASETS_INDEX = "datasets"
EVAL_RUNS_INDEX = "eval_runs"
TRACE_STREAM = "trace.events"


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def generate_api_key(team_id: str) -> str:
    return f"sk-{team_id}-{secrets.token_hex(16)}"


class Store:
    def __init__(self, redis: aioredis.Redis):
        self.r = redis

    async def create_team(
        self, team_id: str, tok_limit: int = 0, inr_limit_micro: int = 0,
        routing_policy: str = "default",
    ) -> dict:
        key = TEAM_PREFIX + team_id
        await self.r.hset(key, mapping={
            "status": "active",
            "tok_limit": str(tok_limit),
            "inr_limit_micro": str(inr_limit_micro),
            "routing_policy": routing_policy,
            "created_at": str(int(time.time())),
        })
        await self.r.sadd(TEAMS_INDEX, team_id)
        await self.r.hset(BUDGET_PREFIX + team_id, mapping={"tok_used": "0", "inr_used_micro": "0"})
        return await self.get_team(team_id)

    async def get_team(self, team_id: str) -> dict | None:
        data = await self.r.hgetall(TEAM_PREFIX + team_id)
        if not data:
            return None
        budget = await self.r.hgetall(BUDGET_PREFIX + team_id)
        return {
            "team_id": team_id,
            "status": data.get("status", "active"),
            "tok_limit": int(data.get("tok_limit", 0)),
            "inr_limit_micro": int(data.get("inr_limit_micro", 0)),
            "routing_policy": data.get("routing_policy", "default"),
            "tok_used": int(budget.get("tok_used", 0)),
            "inr_used_micro": int(budget.get("inr_used_micro", 0)),
            "created_at": int(data.get("created_at", 0)),
        }

    async def list_teams(self) -> list[dict]:
        team_ids = await self.r.smembers(TEAMS_INDEX)
        teams = []
        for tid in sorted(team_ids):
            t = await self.get_team(tid)
            if t:
                teams.append(t)
        return teams

    async def update_team(self, team_id: str, **fields) -> dict | None:
        key = TEAM_PREFIX + team_id
        if not await self.r.exists(key):
            return None
        allowed = {"status", "tok_limit", "inr_limit_micro", "routing_policy"}
        mapping = {k: str(v) for k, v in fields.items() if k in allowed}
        if mapping:
            await self.r.hset(key, mapping=mapping)
        return await self.get_team(team_id)

    async def reset_budget(self, team_id: str) -> dict:
        await self.r.hset(BUDGET_PREFIX + team_id, mapping={"tok_used": "0", "inr_used_micro": "0"})
        return {"team_id": team_id, "tok_used": 0, "inr_used_micro": 0}

    async def issue_key(self, team_id: str, rpm: int = 60) -> dict:
        api_key = generate_api_key(team_id)
        key_id = f"key_{secrets.token_hex(8)}"
        hashed = hash_key(api_key)
        await self.r.hset(KEY_PREFIX + hashed, mapping={
            "key_id": key_id,
            "team_id": team_id,
            "rpm": str(rpm),
            "status": "active",
        })
        await self.r.sadd(TEAM_KEYS_PREFIX + team_id, key_id)
        await self.r.set(KEYMAP_PREFIX + key_id, hashed)
        return {"key_id": key_id, "api_key": api_key, "team_id": team_id, "rpm": rpm}

    async def list_keys(self, team_id: str) -> list[dict]:
        key_ids = await self.r.smembers(TEAM_KEYS_PREFIX + team_id)
        keys = []
        for kid in sorted(key_ids):
            hashed = await self.r.get(KEYMAP_PREFIX + kid)
            if not hashed:
                continue
            data = await self.r.hgetall(KEY_PREFIX + hashed)
            if data:
                keys.append({
                    "key_id": kid,
                    "team_id": data.get("team_id", ""),
                    "rpm": int(data.get("rpm", 0)),
                    "status": data.get("status", ""),
                })
        return keys

    async def revoke_key(self, key_id: str) -> bool:
        hashed = await self.r.get(KEYMAP_PREFIX + key_id)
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

    async def create_prompt(self, prompt_id: str, name: str, template: str) -> dict:
        now = int(time.time())
        meta_key = PROMPT_PREFIX + prompt_id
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
        await self.r.sadd(PROMPTS_INDEX, prompt_id)
        return {"prompt_id": prompt_id, "name": name, "active_version": 1, "latest_version": 1}

    async def get_prompt(self, prompt_id: str) -> dict | None:
        meta = await self.r.hgetall(PROMPT_PREFIX + prompt_id)
        if not meta:
            return None
        active_v = int(meta.get("active_version", 1))
        latest_v = int(meta.get("latest_version", 1))
        v_data = await self.r.hgetall(f"{PROMPT_PREFIX}{prompt_id}:v:{active_v}")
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

    async def get_prompt_version(self, prompt_id: str, version: int) -> dict | None:
        meta = await self.r.hgetall(PROMPT_PREFIX + prompt_id)
        if not meta:
            return None
        v_data = await self.r.hgetall(f"{PROMPT_PREFIX}{prompt_id}:v:{version}")
        if not v_data:
            return None
        return {
            "prompt_id": prompt_id,
            "version": version,
            "template": v_data.get("template", ""),
            "created_at": int(v_data.get("created_at", 0)),
        }

    async def list_prompt_versions(self, prompt_id: str) -> list[dict]:
        meta = await self.r.hgetall(PROMPT_PREFIX + prompt_id)
        if not meta:
            return []
        latest = int(meta.get("latest_version", 1))
        versions = []
        for v in range(1, latest + 1):
            vd = await self.r.hgetall(f"{PROMPT_PREFIX}{prompt_id}:v:{v}")
            if vd:
                versions.append({
                    "version": v,
                    "template": vd.get("template", ""),
                    "created_at": int(vd.get("created_at", 0)),
                })
        return versions

    async def list_prompts(self) -> list[dict]:
        ids = await self.r.smembers(PROMPTS_INDEX)
        prompts = []
        for pid in sorted(ids):
            p = await self.get_prompt(pid)
            if p:
                prompts.append(p)
        return prompts

    async def update_prompt(self, prompt_id: str, template: str) -> dict | None:
        meta_key = PROMPT_PREFIX + prompt_id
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
        return await self.get_prompt(prompt_id)

    async def promote_prompt(self, prompt_id: str, version: int) -> dict | None:
        meta_key = PROMPT_PREFIX + prompt_id
        if not await self.r.exists(meta_key):
            return None
        latest = int(await self.r.hget(meta_key, "latest_version") or 1)
        if version < 1 or version > latest:
            return None
        v_key = f"{meta_key}:v:{version}"
        if not await self.r.exists(v_key):
            return None
        await self.r.hset(meta_key, "active_version", str(version))
        return await self.get_prompt(prompt_id)

    async def render_prompt(self, prompt_id: str, variables: dict, version: int | None = None) -> str | None:
        meta = await self.r.hgetall(PROMPT_PREFIX + prompt_id)
        if not meta:
            return None
        v = version if version is not None else int(meta.get("active_version", 1))
        v_data = await self.r.hgetall(f"{PROMPT_PREFIX}{prompt_id}:v:{v}")
        if not v_data:
            return None
        template = v_data.get("template", "")
        for key, val in variables.items():
            template = template.replace("{{" + key + "}}", str(val))
        return template

    # --- Eval datasets ---

    async def create_dataset(self, dataset_id: str, name: str, prompt_id: str, cases: list[dict]) -> dict:
        now = int(time.time())
        ds_key = DATASET_PREFIX + dataset_id
        await self.r.hset(ds_key, mapping={
            "name": name,
            "prompt_id": prompt_id,
            "created_at": str(now),
            "case_count": str(len(cases)),
        })
        if cases:
            await self.r.delete(f"{ds_key}:cases")
            await self.r.rpush(f"{ds_key}:cases", *[json.dumps(c) for c in cases])
        await self.r.sadd(DATASETS_INDEX, dataset_id)
        return {"dataset_id": dataset_id, "name": name, "prompt_id": prompt_id, "case_count": len(cases)}

    async def get_dataset(self, dataset_id: str) -> dict | None:
        data = await self.r.hgetall(DATASET_PREFIX + dataset_id)
        if not data:
            return None
        cases_raw = await self.r.lrange(f"{DATASET_PREFIX}{dataset_id}:cases", 0, -1)
        cases = [json.loads(c) for c in cases_raw]
        return {
            "dataset_id": dataset_id,
            "name": data.get("name", ""),
            "prompt_id": data.get("prompt_id", ""),
            "case_count": len(cases),
            "cases": cases,
            "created_at": int(data.get("created_at", 0)),
        }

    async def list_datasets(self) -> list[dict]:
        ids = await self.r.smembers(DATASETS_INDEX)
        datasets = []
        for did in sorted(ids):
            data = await self.r.hgetall(DATASET_PREFIX + did)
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

    async def create_eval_run(self, run_id: str, prompt_id: str, dataset_id: str,
                              versions: list[int], models: list[str]) -> dict:
        now = int(time.time())
        run_key = EVAL_RUN_PREFIX + run_id
        await self.r.hset(run_key, mapping={
            "prompt_id": prompt_id,
            "dataset_id": dataset_id,
            "versions": json.dumps(versions),
            "models": json.dumps(models),
            "status": "running",
            "created_at": str(now),
            "finished_at": "0",
        })
        await self.r.zadd(EVAL_RUNS_INDEX, {run_id: now})
        return {
            "run_id": run_id, "prompt_id": prompt_id, "dataset_id": dataset_id,
            "versions": versions, "models": models, "status": "running",
        }

    async def append_eval_result(self, run_id: str, result: dict) -> None:
        await self.r.rpush(f"{EVAL_RUN_PREFIX}{run_id}:results", json.dumps(result))

    async def finish_eval_run(self, run_id: str, status: str = "completed") -> None:
        run_key = EVAL_RUN_PREFIX + run_id
        await self.r.hset(run_key, mapping={
            "status": status,
            "finished_at": str(int(time.time())),
        })

    async def get_eval_run(self, run_id: str) -> dict | None:
        data = await self.r.hgetall(EVAL_RUN_PREFIX + run_id)
        if not data:
            return None
        results_raw = await self.r.lrange(f"{EVAL_RUN_PREFIX}{run_id}:results", 0, -1)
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

    async def list_eval_runs(self) -> list[dict]:
        run_ids = await self.r.zrevrange(EVAL_RUNS_INDEX, 0, 49)
        runs = []
        for rid in run_ids:
            data = await self.r.hgetall(EVAL_RUN_PREFIX + rid)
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

    async def read_traces(self, count: int = 50, team_id: str | None = None) -> list[dict]:
        raw = await self.r.xrevrange(TRACE_STREAM, count=count * 3 if team_id else count)
        traces = []
        for entry_id, fields in raw:
            data = fields.get("data") or fields.get("event")
            if not data:
                continue
            try:
                ev = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                continue
            if team_id and ev.get("team_id") != team_id:
                continue
            ev["_id"] = entry_id
            traces.append(ev)
            if len(traces) >= count:
                break
        return traces

    async def dashboard_stats(self) -> dict:
        team_ids = await self.r.smembers(TEAMS_INDEX)
        total_teams = len(team_ids)
        active_teams = 0
        total_tok = 0
        total_inr = 0
        for tid in team_ids:
            team = await self.r.hgetall(TEAM_PREFIX + tid)
            if team.get("status") == "active":
                active_teams += 1
            bud = await self.r.hgetall(BUDGET_PREFIX + tid)
            total_tok += int(bud.get("tok_used", 0))
            total_inr += int(bud.get("inr_used_micro", 0))
        trace_len = await self.r.xlen(TRACE_STREAM)
        return {
            "total_teams": total_teams,
            "active_teams": active_teams,
            "total_tokens_used": total_tok,
            "total_inr_used_micro": total_inr,
            "trace_events": trace_len,
        }

    async def dashboard_analytics(self, window_seconds: int = 3600) -> dict:
        now = time.time()
        cutoff = now - window_seconds
        cutoff_ms = str(int(cutoff * 1000))
        raw = await self.r.xrange(TRACE_STREAM, min=cutoff_ms)

        latencies: list[float] = []
        total = 0
        errors = 0
        per_team: dict[str, dict] = {}
        per_provider: dict[str, dict] = {}
        per_model: dict[str, int] = {}
        time_buckets: dict[int, dict] = {}

        for entry_id, fields in raw:
            data = fields.get("data") or fields.get("event")
            if not data:
                continue
            try:
                ev = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                continue
            if "latency_ms" not in ev:
                continue

            total += 1
            status = int(ev.get("status", 0))
            lat = float(ev.get("latency_ms", 0))
            team = ev.get("team_id", "unknown")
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
