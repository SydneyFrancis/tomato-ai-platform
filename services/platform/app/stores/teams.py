"""Teams and their budgets.

The live budget counters are in Redis, where the gateway's Lua scripts change them. The ledger behind them is in
Postgres (usage_events, budgets).
"""

from __future__ import annotations

import json
import secrets

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from ..config import DEFAULT_INR_LIMIT, DEFAULT_TOK_LIMIT, MICRO_INR
from ..models import Budget, Tenant, UsageEvent
from ..redis_keys import PLATFORM, is_tenant_id, key
from .base import CachedStore, seconds

ZERO_BUDGET = {"tok_used": 0, "inr_used_micro": 0}
TEAM_FIELDS = {"status", "tok_limit", "inr_limit_micro", "routing_policy", "budget_policy"}


def _team_dict(tenant: Tenant, budget: dict) -> dict:
    return {
        "tenant_id": tenant.tenant_id,
        "name": tenant.name,
        "status": tenant.status,
        "tok_limit": tenant.tok_limit,
        "inr_limit_micro": tenant.inr_limit_micro,
        "routing_policy": tenant.routing_policy,
        "budget_policy": tenant.budget_policy,
        "tok_used": int(budget.get("tok_used", 0)),
        "inr_used_micro": int(budget.get("inr_used_micro", 0)),
        "created_at": seconds(tenant.created_at),
    }


class TeamStore(CachedStore):
    async def create_team(
        self, name: str = "", tok_limit: int = DEFAULT_TOK_LIMIT, inr_limit_micro: int = DEFAULT_INR_LIMIT * MICRO_INR,
        routing_policy: str = "default", budget_policy: str = "soft",
    ) -> dict:
        async with self.Session(PLATFORM) as session:
            tenant = Tenant(
                name=name, tok_limit=tok_limit,
                inr_limit_micro=inr_limit_micro, routing_policy=routing_policy,
                budget_policy=budget_policy,
            )
            session.add(tenant)
            await session.commit()
            await session.refresh(tenant)
            tenant_id = tenant.tenant_id
        await self.r.hset(key("bud", tenant_id), mapping=ZERO_BUDGET)
        await self._cache_tenant(tenant)
        return _team_dict(tenant, ZERO_BUDGET)

    async def get_team(self, tenant_id: int) -> dict | None:
        if tenant_id == PLATFORM or not is_tenant_id(tenant_id):
            return None
        async with self.Session(tenant_id) as session:
            tenant = await session.get(Tenant, tenant_id)
        if not tenant:
            return None
        return _team_dict(tenant, await self.r.hgetall(key("bud", tenant_id)))

    async def all_teams(self) -> list[Tenant]:
        async with self.Session(PLATFORM) as session:
            result = await session.execute(
                select(Tenant).where(Tenant.tenant_id > PLATFORM).order_by(Tenant.tenant_id),
            )
            return list(result.scalars())

    async def list_teams(self) -> list[dict]:
        teams = await self.all_teams()
        async with self.r.pipeline(transaction=False) as pipe:
            for t in teams:
                pipe.hgetall(key("bud", t.tenant_id))
            budgets = await pipe.execute()
        return [_team_dict(t, budget) for t, budget in zip(teams, budgets, strict=True)]

    async def update_team(self, tenant_id: int, **fields) -> dict | None:
        updates = {k: v for k, v in fields.items() if k in TEAM_FIELDS}
        if not updates:
            return await self.get_team(tenant_id)
        async with self.Session(tenant_id) as session:
            tenant = await session.get(Tenant, tenant_id)
            if not tenant:
                return None
            for k, v in updates.items():
                setattr(tenant, k, v)
            await session.commit()
        await self._cache_tenant(tenant)
        return await self.get_team(tenant_id)

    async def tenants_in(self, tenant_id: int) -> list[int]:
        """The tenants a session covers: its own, or all of them for the platform."""
        return [tenant_id] if tenant_id != PLATFORM else [PLATFORM, *(t.tenant_id for t in await self.all_teams())]

    async def set_blocked_topics(self, tenant_id: int, topics: list[str]) -> None:
        async with self.Session(tenant_id) as session:
            await session.execute(
                update(Tenant).where(Tenant.tenant_id == tenant_id).values(blocked_topics=topics),
            )
            await session.commit()
        await self.r.hset(f"tenant:{tenant_id}", "blocked_topics", json.dumps(topics))

    async def reset_budget(self, tenant_id: int) -> dict:
        await self.record_usage(tenant_id, "reset", secrets.token_hex(8))
        await self.r.hset(key("bud", tenant_id), mapping=ZERO_BUDGET)
        return {"tenant_id": tenant_id, **ZERO_BUDGET}

    async def record_usage(
        self, tenant_id: int, kind: str, request_id: str, *, tokens: int = 0, cost_micro: int = 0,
        key_id: str | None = None, model: str | None = None, reason: str = "",
    ) -> bool:
        """Add a charge, refund or reset to the ledger. False when it is already there."""
        if tenant_id == PLATFORM:
            return False
        async with self.Session(tenant_id) as session:
            result = await session.execute(insert(UsageEvent).values(
                tenant_id=tenant_id, kind=kind, request_id=request_id, tokens=tokens, cost_micro=cost_micro,
                key_id=key_id, model=model, reason=reason,
            ).on_conflict_do_nothing())
            await session.commit()
        return result.rowcount == 1

    async def _cache_tenant(self, tenant: Tenant) -> None:
        topics = tenant.blocked_topics
        await self.r.hset(f"tenant:{tenant.tenant_id}", mapping={
            "tenant_id": tenant.tenant_id, "status": tenant.status,
            "tok_limit": tenant.tok_limit, "inr_limit_micro": tenant.inr_limit_micro,
            "routing_policy": tenant.routing_policy, "budget_policy": tenant.budget_policy,
            "blocked_topics": topics if isinstance(topics, str) else json.dumps(topics),
        })
        await self.r.hset("tenants", str(tenant.tenant_id), tenant.name)

    async def sync(self) -> None:
        for tenant in await self.all_teams():
            await self._cache_tenant(tenant)
        async with self.Session(PLATFORM) as session:
            budgets = (await session.execute(select(Budget))).scalars().all()
        for b in budgets:  # only fills in a counter that Redis lost
            await self.r.hsetnx(key("bud", b.tenant_id), "tok_used", b.tok_used)
            await self.r.hsetnx(key("bud", b.tenant_id), "inr_used_micro", b.inr_used_micro)
