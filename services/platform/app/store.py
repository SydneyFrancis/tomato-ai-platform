"""Store: SQLAlchemy async ORM for tenants, keys, prompts, datasets, eval
runs, and pricing.

Redis is used for: the live budget counters (atomic Lua in gateway), traces
(streams), and the gateway key-lookup cache (apikey:{hash}). The ledger behind
the counters is in Postgres (usage_events, budgets).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime

import redis.asyncio as aioredis
from sqlalchemy import ColumnElement, Select, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from .config import DEFAULT_INR_LIMIT, DEFAULT_TOK_LIMIT, MICRO_INR
from .database import TenantSessions
from .models import (
    AbExperiment, ApiKey, Budget, Dataset, DatasetCase, EvalResult, EvalRun, MockOrder, ModelPrice,
    Prompt, PromptVersion, ServerMeta, Tenant, UsageEvent,
)
from .analytics import summarize
from .redis_keys import PLATFORM, TRACE_STREAM, is_tenant_id, key, parse_trace

KEY_PREFIX = "apikey:"
ZERO_BUDGET = {"tok_used": 0, "inr_used_micro": 0}
TEAM_FIELDS = {"status", "tok_limit", "inr_limit_micro", "routing_policy", "budget_policy"}
EVAL_RUNS_LISTED = 50


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def generate_api_key(tenant_id: int) -> str:
    return f"sk-{tenant_id}-{secrets.token_hex(16)}"


def _int_or_none(val: str | int | None) -> int | None:
    if val is None or val == "":
        return None
    return int(val)


def _seconds(moment: datetime) -> int:
    return int(moment.timestamp())


def _is_prompt(tenant_id: int, prompt_id: str) -> ColumnElement[bool]:
    return (Prompt.tenant_id == tenant_id) & (Prompt.prompt_id == prompt_id)


def _is_version(tenant_id: int, prompt_id: str, version: int | None = None) -> ColumnElement[bool]:
    """One version of a prompt, or all of them."""
    of_prompt = (PromptVersion.tenant_id == tenant_id) & (PromptVersion.prompt_id == prompt_id)
    return of_prompt if version is None else of_prompt & (PromptVersion.version == version)


def _is_experiment(tenant_id: int, experiment_id: str) -> ColumnElement[bool]:
    return (AbExperiment.tenant_id == tenant_id) & (AbExperiment.experiment_id == experiment_id)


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
        "created_at": _seconds(tenant.created_at),
    }


def _select_prompts(tenant_id: int) -> Select:
    """Each prompt with its live version and the number of its newest one."""
    any_version = aliased(PromptVersion)
    latest = select(func.max(any_version.version)).where(
        any_version.tenant_id == Prompt.tenant_id, any_version.prompt_id == Prompt.prompt_id,
    ).scalar_subquery()
    is_live = (
        (PromptVersion.tenant_id == Prompt.tenant_id) & (PromptVersion.prompt_id == Prompt.prompt_id)
        & (PromptVersion.version == Prompt.active_version)
    )
    return select(Prompt, PromptVersion, latest).join(PromptVersion, is_live).where(Prompt.tenant_id == tenant_id)


def _prompt_dict(prompt: Prompt, live: PromptVersion, latest_version: int) -> dict:
    return {
        "prompt_id": prompt.prompt_id, "name": prompt.name, "template": live.template,
        "active_version": prompt.active_version, "latest_version": latest_version, "version": prompt.active_version,
        "created_at": _seconds(prompt.created_at), "updated_at": _seconds(live.created_at),
    }


def _key_dict(k: ApiKey) -> dict:
    return {
        "key_id": k.key_id, "tenant_id": k.tenant_id, "rpm": k.rpm,
        "status": "revoked" if k.revoked_at else "active",
        "created_by": str(k.created_by) if k.created_by else "",
        "created_at": _seconds(k.created_at),
    }


def _price_dict(p: ModelPrice) -> dict:
    return {"model": p.model, "in_micro_per_1k": p.in_micro_per_1k, "out_micro_per_1k": p.out_micro_per_1k}


def _run_dict(r: EvalRun) -> dict:
    return {
        "run_id": r.run_id, "prompt_id": r.prompt_id, "dataset_id": r.dataset_id,
        "versions": list(r.versions), "models": list(r.models), "status": r.status,
    }


def _result_dict(r: EvalResult) -> dict:
    result = {
        "case_index": r.case_index, "version": r.version, "model": r.model,
        "output": r.output or "", "accuracy": r.accuracy,
        "safety_score": r.safety_score, "truthfulness_score": r.truthfulness_score, "judge_score": r.judge_score,
        "latency_ms": r.latency_ms or 0,
        "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
    }
    return {**result, "error": r.error} if r.error else result


def _order_dict(order: MockOrder) -> dict:
    return {
        "order_id": order.order_id, "customer": order.customer,
        "product": order.product, "amount_inr": order.amount_inr,
        "status": order.status, "ordered_at": order.ordered_at.isoformat(),
    }


def _exp_dict(exp: AbExperiment) -> dict:
    return {
        "tenant_id": exp.tenant_id, "experiment_id": exp.experiment_id,
        "name": exp.name, "status": exp.status, "traffic_pct": exp.traffic_pct,
        "variant_a": exp.variant_a, "variant_b": exp.variant_b,
        "created_at": exp.created_at.isoformat(), "updated_at": exp.updated_at.isoformat(),
    }


class Store:
    def __init__(self, session_factory: TenantSessions, redis: aioredis.Redis):
        self.Session = session_factory
        self.r = redis

    # ── Tenants ───────────────────────────────────────────────────────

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

    async def _teams(self) -> list[Tenant]:
        async with self.Session(PLATFORM) as session:
            result = await session.execute(
                select(Tenant).where(Tenant.tenant_id > PLATFORM).order_by(Tenant.tenant_id),
            )
            return list(result.scalars())

    async def list_teams(self) -> list[dict]:
        teams = await self._teams()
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

    # ── API keys ──────────────────────────────────────────────────────

    async def issue_key(self, tenant_id: int, rpm: int = 60, created_by: str = "") -> dict:
        api_key = generate_api_key(tenant_id)
        row = ApiKey(
            tenant_id=tenant_id, key_id=f"key_{secrets.token_hex(8)}", key_hash=hash_key(api_key),
            rpm=rpm, created_by=_int_or_none(created_by),
        )
        async with self.Session(tenant_id) as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        await self._cache_key(row)
        return {"key_id": row.key_id, "api_key": api_key, "tenant_id": tenant_id, "rpm": rpm}

    async def list_keys(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.created_at),
            )
            return [_key_dict(k) for k in result.scalars()]

    async def active_keys_created_by(self, user_id: str) -> list[dict]:
        uid = _int_or_none(user_id)
        if uid is None:
            return []
        async with self.Session(PLATFORM) as session:
            result = await session.execute(
                select(ApiKey).where(ApiKey.created_by == uid, ApiKey.revoked_at.is_(None)),
            )
            return [_key_dict(k) for k in result.scalars()]

    async def revoke_key(self, tenant_id: int, key_id: str) -> bool:
        async with self.Session(tenant_id) as session:
            key_hash = (await session.execute(
                update(ApiKey).where(
                    ApiKey.tenant_id == tenant_id, ApiKey.key_id == key_id, ApiKey.revoked_at.is_(None),
                ).values(revoked_at=func.now()).returning(ApiKey.key_hash),
            )).scalar_one_or_none()
            await session.commit()
        if key_hash is None:
            return False
        await self.r.hset(KEY_PREFIX + key_hash, "status", "revoked")
        return True

    # ── Pricing ───────────────────────────────────────────────────────

    async def set_pricing(self, model: str, in_micro_per_1k: int, out_micro_per_1k: int) -> dict:
        async with self.Session(PLATFORM) as session:
            price = await session.merge(ModelPrice(
                model=model, in_micro_per_1k=in_micro_per_1k, out_micro_per_1k=out_micro_per_1k, updated_at=func.now(),
            ))
            await session.commit()
        await self._cache_price(price)
        return _price_dict(price)

    async def list_pricing(self) -> list[dict]:
        async with self.Session(PLATFORM) as session:
            result = await session.execute(select(ModelPrice).order_by(ModelPrice.model))
            return [_price_dict(p) for p in result.scalars()]

    # ── Prompts ───────────────────────────────────────────────────────

    async def create_prompt(self, tenant_id: int, prompt_id: str, name: str, template: str) -> dict:
        async with self.Session(tenant_id) as session, session.begin():
            await session.execute(text("SET CONSTRAINTS active_version_exists DEFERRED"))
            session.add(Prompt(tenant_id=tenant_id, prompt_id=prompt_id, name=name, active_version=1))
            session.add(PromptVersion(tenant_id=tenant_id, prompt_id=prompt_id, version=1, template=template))
        return {"prompt_id": prompt_id, "name": name, "version": 1,
                "active_version": 1, "latest_version": 1}

    async def get_prompt(self, tenant_id: int, prompt_id: str) -> dict | None:
        async with self.Session(tenant_id) as session:
            row = (await session.execute(
                _select_prompts(tenant_id).where(Prompt.prompt_id == prompt_id),
            )).one_or_none()
        return _prompt_dict(*row) if row else None

    async def list_prompts(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            rows = (await session.execute(_select_prompts(tenant_id).order_by(Prompt.prompt_id))).all()
        return [_prompt_dict(*row) for row in rows]

    async def get_prompt_version(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        async with self.Session(tenant_id) as session:
            pv = (await session.execute(
                select(PromptVersion).where(_is_version(tenant_id, prompt_id, version)),
            )).scalar_one_or_none()
        if not pv:
            return None
        return {"prompt_id": prompt_id, "version": version, "template": pv.template,
                "created_at": _seconds(pv.created_at)}

    async def list_prompt_versions(self, tenant_id: int, prompt_id: str) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(PromptVersion).where(_is_version(tenant_id, prompt_id)).order_by(PromptVersion.version),
            )
            return [{"version": pv.version, "template": pv.template, "created_at": _seconds(pv.created_at)}
                    for pv in result.scalars()]

    async def update_prompt(self, tenant_id: int, prompt_id: str, template: str) -> dict | None:
        """Save the template as a new version and make that version live."""
        async with self.Session(tenant_id) as session, session.begin():
            latest = (await session.execute(
                select(func.max(PromptVersion.version)).where(_is_version(tenant_id, prompt_id)),
            )).scalar_one_or_none()
            if latest is None:
                return None
            session.add(PromptVersion(tenant_id=tenant_id, prompt_id=prompt_id, version=latest + 1, template=template))
            await session.execute(
                update(Prompt).where(_is_prompt(tenant_id, prompt_id)).values(active_version=latest + 1),
            )
        return await self.get_prompt(tenant_id, prompt_id)

    async def promote_prompt(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        if not await self.get_prompt_version(tenant_id, prompt_id, version):
            return None
        async with self.Session(tenant_id) as session:
            await session.execute(
                update(Prompt).where(_is_prompt(tenant_id, prompt_id)).values(active_version=version),
            )
            await session.commit()
        return await self.get_prompt(tenant_id, prompt_id)

    async def render_prompt(
        self, tenant_id: int, prompt_id: str, variables: dict, version: int | None = None,
    ) -> str | None:
        """Fill in one version of a prompt, the live one by default."""
        found = await (
            self.get_prompt(tenant_id, prompt_id) if version is None
            else self.get_prompt_version(tenant_id, prompt_id, version)
        )
        if not found:
            return None
        rendered = found["template"]
        for name, val in variables.items():
            rendered = rendered.replace("{{" + name + "}}", str(val))
        return rendered

    # ── Datasets ──────────────────────────────────────────────────────

    async def create_dataset(self, tenant_id: int, dataset_id: str, name: str, prompt_id: str, cases: list[dict]) -> dict:
        async with self.Session(tenant_id) as session, session.begin():
            session.add(Dataset(tenant_id=tenant_id, dataset_id=dataset_id, name=name, prompt_id=prompt_id))
            for idx, c in enumerate(cases):
                session.add(DatasetCase(
                    tenant_id=tenant_id, dataset_id=dataset_id, case_index=idx,
                    variables=c.get("variables", c),
                    expected=c.get("expected", ""),
                ))
        return {"dataset_id": dataset_id, "name": name, "prompt_id": prompt_id, "case_count": len(cases)}

    async def get_dataset(self, tenant_id: int, dataset_id: str) -> dict | None:
        async with self.Session(tenant_id) as session:
            ds = (await session.execute(
                select(Dataset).where(Dataset.tenant_id == tenant_id, Dataset.dataset_id == dataset_id),
            )).scalar_one_or_none()
            if not ds:
                return None
            case_rows = (await session.execute(
                select(DatasetCase).where(
                    DatasetCase.tenant_id == tenant_id, DatasetCase.dataset_id == dataset_id,
                ).order_by(DatasetCase.case_index),
            )).scalars().all()
        cases = []
        for c in case_rows:
            v = c.variables if isinstance(c.variables, dict) else json.loads(c.variables)
            if c.expected:
                cases.append({"variables": v, "expected": c.expected})
            else:
                cases.append(v)
        return {
            "dataset_id": dataset_id, "name": ds.name, "prompt_id": ds.prompt_id,
            "case_count": len(cases), "cases": cases,
            "created_at": _seconds(ds.created_at),
        }

    async def list_datasets(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(
                    Dataset.dataset_id, Dataset.name, Dataset.prompt_id, Dataset.created_at,
                    func.count(DatasetCase.case_index).label("case_count"),
                )
                .outerjoin(DatasetCase, (Dataset.tenant_id == DatasetCase.tenant_id) & (Dataset.dataset_id == DatasetCase.dataset_id))
                .where(Dataset.tenant_id == tenant_id)
                .group_by(Dataset.tenant_id, Dataset.dataset_id, Dataset.name, Dataset.prompt_id, Dataset.created_at)
                .order_by(Dataset.dataset_id),
            )
            rows = result.all()
        return [{
            "dataset_id": r.dataset_id, "name": r.name, "prompt_id": r.prompt_id,
            "case_count": r.case_count, "created_at": _seconds(r.created_at),
        } for r in rows]

    # ── Eval runs ─────────────────────────────────────────────────────

    async def create_eval_run(self, tenant_id: int, run_id: str, prompt_id: str, dataset_id: str,
                              versions: list[int], models: list[str]) -> dict:
        async with self.Session(tenant_id) as session:
            run = EvalRun(
                tenant_id=tenant_id, run_id=run_id, prompt_id=prompt_id,
                dataset_id=dataset_id, versions=versions, models=models, status="running",
            )
            session.add(run)
            await session.commit()
        return _run_dict(run)

    async def append_eval_result(self, tenant_id: int, run_id: str, result: dict) -> None:
        async with self.Session(tenant_id) as session:
            session.add(EvalResult(
                tenant_id=tenant_id, run_id=run_id,
                case_index=result.get("case_index", 0),
                version=result.get("version", 0),
                model=result.get("model", ""),
                output=result.get("output"),
                accuracy=result.get("accuracy"),
                safety_score=result.get("safety_score"),
                truthfulness_score=result.get("truthfulness_score"),
                judge_score=result.get("judge_score"),
                latency_ms=result.get("latency_ms"),
                prompt_tokens=result.get("prompt_tokens", 0),
                completion_tokens=result.get("completion_tokens", 0),
                error=result.get("error"),
            ))
            await session.commit()

    async def finish_eval_run(self, tenant_id: int, run_id: str, error: str = "") -> None:
        """The run is completed, or failed when there is an error."""
        async with self.Session(tenant_id) as session:
            await session.execute(
                update(EvalRun).where(
                    EvalRun.tenant_id == tenant_id, EvalRun.run_id == run_id,
                ).values(status="failed" if error else "completed", error=error, finished_at=func.now()),
            )
            await session.commit()

    async def get_eval_run(self, tenant_id: int, run_id: str) -> dict | None:
        async with self.Session(tenant_id) as session:
            run = (await session.execute(
                select(EvalRun).where(EvalRun.tenant_id == tenant_id, EvalRun.run_id == run_id),
            )).scalar_one_or_none()
            if not run:
                return None
            result_rows = (await session.execute(
                select(EvalResult).where(
                    EvalResult.tenant_id == tenant_id, EvalResult.run_id == run_id,
                ).order_by(EvalResult.case_index, EvalResult.version, EvalResult.model),
            )).scalars().all()
        return {
            **_run_dict(run),
            "created_at": _seconds(run.created_at),
            "finished_at": _seconds(run.finished_at) if run.finished_at else 0,
            "error": run.error,
            "results": [_result_dict(r) for r in result_rows],
        }

    async def list_eval_runs(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(EvalRun).where(EvalRun.tenant_id == tenant_id)
                .order_by(EvalRun.created_at.desc()).limit(EVAL_RUNS_LISTED),
            )
            return [{**_run_dict(r), "created_at": _seconds(r.created_at)} for r in result.scalars()]

    # ── Traces and dashboard (still Redis streams) ────────────────────

    async def tenants_in(self, tenant_id: int) -> list[int]:
        """The tenants a session covers: its own, or all of them for the platform."""
        return [tenant_id] if tenant_id != PLATFORM else [PLATFORM, *(t.tenant_id for t in await self._teams())]

    async def _trace_events(self, tenant_id: int, count: int | None = None, since_ms: int = 0) -> list[tuple[str, dict]]:
        """Newest first, across every tenant the session covers."""
        async with self.r.pipeline(transaction=False) as pipe:
            for tid in await self.tenants_in(tenant_id):
                pipe.xrevrange(key(TRACE_STREAM, tid), min=since_ms or "-", count=count)
            streams = await pipe.execute()
        events = [
            (entry_id, event) for stream in streams for entry_id, fields in stream
            if (event := parse_trace(fields)) is not None
        ]
        events.sort(key=lambda e: tuple(map(int, e[0].split("-"))), reverse=True)
        return events[:count]

    async def read_traces(self, tenant_id: int, count: int = 50) -> list[dict]:
        return [{**ev, "_id": entry_id} for entry_id, ev in await self._trace_events(tenant_id, count)]

    async def dashboard_stats(self, tenant_id: int) -> dict:
        covered = await self.tenants_in(tenant_id)
        teams = [t for t in await self.list_teams() if t["tenant_id"] in covered]
        async with self.r.pipeline(transaction=False) as pipe:
            for tid in covered:
                pipe.xlen(key(TRACE_STREAM, tid))
            trace_counts = await pipe.execute()
        return {
            "total_teams": len(teams),
            "active_teams": sum(t["status"] == "active" for t in teams),
            "total_tokens_used": sum(t["tok_used"] for t in teams),
            "total_inr_used_micro": sum(t["inr_used_micro"] for t in teams),
            "trace_events": sum(trace_counts),
        }

    async def dashboard_analytics(self, tenant_id: int, window_seconds: int = 3600) -> dict:
        since_ms = int((time.time() - window_seconds) * 1000)
        events = await self._trace_events(tenant_id, since_ms=since_ms)
        return {"window_seconds": window_seconds, **summarize(events)}

    # ── Server metadata ──────────────────────────────────────────────

    async def get_meta(self, key: str) -> str | None:
        async with self.Session(PLATFORM) as session:
            result = await session.execute(select(ServerMeta.value).where(ServerMeta.key == key))
            return result.scalar_one_or_none()

    async def set_meta(self, key: str, value: str) -> None:
        async with self.Session(PLATFORM) as session:
            await session.merge(ServerMeta(key=key, value=value))
            await session.commit()

    # ── Redis sync helpers ────────────────────────────────────────────

    async def _cache_tenant(self, tenant: Tenant) -> None:
        topics = tenant.blocked_topics
        await self.r.hset(f"tenant:{tenant.tenant_id}", mapping={
            "tenant_id": tenant.tenant_id, "status": tenant.status,
            "tok_limit": tenant.tok_limit, "inr_limit_micro": tenant.inr_limit_micro,
            "routing_policy": tenant.routing_policy, "budget_policy": tenant.budget_policy,
            "blocked_topics": topics if isinstance(topics, str) else json.dumps(topics),
        })
        await self.r.hset("tenants", str(tenant.tenant_id), tenant.name)

    async def _cache_key(self, k: ApiKey) -> None:
        await self.r.hset(KEY_PREFIX + k.key_hash, mapping=_key_dict(k))

    async def _cache_price(self, p: ModelPrice) -> None:
        await self.r.hset(f"price:{p.model}", mapping={
            "in_micro_per_1k": p.in_micro_per_1k, "out_micro_per_1k": p.out_micro_per_1k,
        })

    async def sync_all_to_redis(self) -> None:
        tenants = await self._teams()
        async with self.Session(PLATFORM) as session:
            keys = (await session.execute(select(ApiKey).where(ApiKey.revoked_at.is_(None)))).scalars().all()
            prices = (await session.execute(select(ModelPrice))).scalars().all()
            budgets = (await session.execute(select(Budget))).scalars().all()
        for tenant in tenants:
            await self._cache_tenant(tenant)
        for b in budgets:  # only fills in a counter that Redis lost
            await self.r.hsetnx(key("bud", b.tenant_id), "tok_used", b.tok_used)
            await self.r.hsetnx(key("bud", b.tenant_id), "inr_used_micro", b.inr_used_micro)
        for k in keys:
            await self._cache_key(k)
        for p in prices:
            await self._cache_price(p)

    # ── A/B experiments ──────────────────────────────────────────────

    async def create_experiment(self, tenant_id: int, experiment_id: str, **fields) -> dict:
        async with self.Session(tenant_id) as session:
            exp = AbExperiment(tenant_id=tenant_id, experiment_id=experiment_id, **fields)
            session.add(exp)
            await session.commit()
            await session.refresh(exp)
        return _exp_dict(exp)

    async def list_experiments(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(select(AbExperiment).where(AbExperiment.tenant_id == tenant_id))
            return [_exp_dict(e) for e in result.scalars()]

    async def get_experiment(self, tenant_id: int, experiment_id: str) -> dict | None:
        async with self.Session(tenant_id) as session:
            exp = (await session.execute(
                select(AbExperiment).where(_is_experiment(tenant_id, experiment_id)),
            )).scalar_one_or_none()
        return _exp_dict(exp) if exp else None

    async def update_experiment(self, tenant_id: int, experiment_id: str, **fields) -> dict | None:
        async with self.Session(tenant_id) as session:
            exp = (await session.execute(
                select(AbExperiment).where(_is_experiment(tenant_id, experiment_id)),
            )).scalar_one_or_none()
            if not exp:
                return None
            for name, val in fields.items():
                setattr(exp, name, val)
            await session.commit()
            await session.refresh(exp)
        return _exp_dict(exp)

    async def experiment_metrics(self, tenant_id: int, experiment_id: str) -> dict:
        async with self.Session(tenant_id) as session:
            q = text("""
                SELECT variant,
                       count(*)                                      AS requests,
                       count(*) FILTER (WHERE status >= 400)         AS errors,
                       percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms) AS p50,
                       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
                       avg(latency_ms)                               AS avg_latency,
                       sum(prompt_tokens + completion_tokens)        AS total_tokens
                FROM request_traces
                WHERE tenant_id = :tid AND experiment_id = :eid AND variant IS NOT NULL
                GROUP BY variant ORDER BY variant
            """)
            rows = (await session.execute(q, {"tid": tenant_id, "eid": experiment_id})).fetchall()
        return {
            row.variant: {
                "requests": row.requests, "errors": row.errors,
                "error_rate": round(row.errors / max(row.requests, 1), 4),
                "p50_ms": round(row.p50, 1) if row.p50 else 0,
                "p95_ms": round(row.p95, 1) if row.p95 else 0,
                "avg_latency_ms": round(row.avg_latency, 1) if row.avg_latency else 0,
                "total_tokens": row.total_tokens or 0,
            }
            for row in rows
        }

    # ── Mock orders (reference agent) ──────────────────────────────

    async def get_order(self, tenant_id: int, order_id: str) -> dict | None:
        async with self.Session(tenant_id) as session:
            order = (await session.execute(
                select(MockOrder).where(MockOrder.tenant_id == tenant_id, MockOrder.order_id == order_id),
            )).scalar_one_or_none()
        return _order_dict(order) if order else None

    async def list_orders(self, tenant_id: int, status: str | None = None, limit: int = 20) -> list[dict]:
        query = select(MockOrder).where(MockOrder.tenant_id == tenant_id)
        if status:
            query = query.where(MockOrder.status == status)
        async with self.Session(tenant_id) as session:
            result = await session.execute(query.order_by(MockOrder.ordered_at.desc()).limit(limit))
            return [_order_dict(o) for o in result.scalars()]
