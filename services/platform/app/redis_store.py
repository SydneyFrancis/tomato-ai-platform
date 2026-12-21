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
TEAMS_INDEX = "teams"
PROMPTS_INDEX = "prompts"
TRACE_STREAM = "trace.events"


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def generate_api_key(team_id: str) -> str:
    return f"sk-{team_id}-{secrets.token_hex(16)}"


class Store:
    def __init__(self, redis: aioredis.Redis):
        self.r = redis

    async def create_team(
        self, team_id: str, tok_limit: int = 0, inr_limit_micro: int = 0
    ) -> dict:
        key = TEAM_PREFIX + team_id
        await self.r.hset(key, mapping={
            "status": "active",
            "tok_limit": str(tok_limit),
            "inr_limit_micro": str(inr_limit_micro),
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
        allowed = {"status", "tok_limit", "inr_limit_micro"}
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

    async def create_prompt(self, prompt_id: str, name: str, template: str, version: int = 1) -> dict:
        now = int(time.time())
        await self.r.hset(PROMPT_PREFIX + prompt_id, mapping={
            "name": name,
            "template": template,
            "version": str(version),
            "created_at": str(now),
            "updated_at": str(now),
        })
        await self.r.sadd(PROMPTS_INDEX, prompt_id)
        return {"prompt_id": prompt_id, "name": name, "version": version}

    async def get_prompt(self, prompt_id: str) -> dict | None:
        data = await self.r.hgetall(PROMPT_PREFIX + prompt_id)
        if not data:
            return None
        return {
            "prompt_id": prompt_id,
            "name": data.get("name", ""),
            "template": data.get("template", ""),
            "version": int(data.get("version", 1)),
            "created_at": int(data.get("created_at", 0)),
            "updated_at": int(data.get("updated_at", 0)),
        }

    async def list_prompts(self) -> list[dict]:
        ids = await self.r.smembers(PROMPTS_INDEX)
        prompts = []
        for pid in sorted(ids):
            p = await self.get_prompt(pid)
            if p:
                prompts.append(p)
        return prompts

    async def update_prompt(self, prompt_id: str, template: str) -> dict | None:
        key = PROMPT_PREFIX + prompt_id
        if not await self.r.exists(key):
            return None
        version = int(await self.r.hget(key, "version") or 1)
        await self.r.hset(key, mapping={
            "template": template,
            "version": str(version + 1),
            "updated_at": str(int(time.time())),
        })
        return await self.get_prompt(prompt_id)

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
