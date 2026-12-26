"""Store: SQLAlchemy async ORM for tenants, keys, prompts, datasets, eval
runs, and pricing.

Redis is used for: budgets (atomic Lua in gateway), traces (streams),
and the gateway key-lookup cache (apikey:{hash}).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time

import redis.asyncio as aioredis
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import (
    ApiKey, Dataset, DatasetCase, EvalResult, EvalRun, ModelPrice,
    Prompt, PromptVersion, ServerMeta, Tenant,
)
from .redis_keys import PLATFORM, is_tenant_id, key

KEY_PREFIX = "apikey:"


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def generate_api_key(tenant_id: int) -> str:
    return f"sk-{tenant_id}-{secrets.token_hex(16)}"


def _int_or_none(val: str | int | None) -> int | None:
    if val is None or val == "":
        return None
    return int(val)


class Store:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], redis: aioredis.Redis):
        self.Session = session_factory
        self.r = redis

    # ── Tenants ───────────────────────────────────────────────────────

    async def create_team(
        self, name: str = "", tok_limit: int = 0, inr_limit_micro: int = 0,
        routing_policy: str = "default", budget_policy: str = "soft",
    ) -> dict:
        async with self.Session() as session:
            tenant = Tenant(
                name=name, tok_limit=tok_limit,
                inr_limit_micro=inr_limit_micro, routing_policy=routing_policy,
                budget_policy=budget_policy,
            )
            session.add(tenant)
            await session.commit()
            await session.refresh(tenant)
            tenant_id = tenant.tenant_id
        await self.r.hset(f"bud:{tenant_id}", mapping={"tok_used": "0", "inr_used_micro": "0"})
        await self._sync_tenant_to_redis(tenant_id, tenant)
        return await self.get_team(tenant_id)

    async def get_team(self, tenant_id: int) -> dict | None:
        if tenant_id == PLATFORM or not is_tenant_id(tenant_id):
            return None
        async with self.Session() as session:
            tenant = await session.get(Tenant, tenant_id)
        if not tenant:
            return None
        budget = await self.r.hgetall(f"bud:{tenant_id}")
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
            "created_at": int(tenant.created_at.timestamp()),
        }

    async def list_teams(self) -> list[dict]:
        async with self.Session() as session:
            result = await session.execute(
                select(Tenant.tenant_id).where(Tenant.tenant_id > 0).order_by(Tenant.tenant_id),
            )
            tids = result.scalars().all()
        return [t for tid in tids if (t := await self.get_team(tid))]

    async def update_team(self, tenant_id: int, **fields) -> dict | None:
        allowed = {"status", "tok_limit", "inr_limit_micro", "routing_policy", "budget_policy"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return await self.get_team(tenant_id)
        async with self.Session() as session:
            tenant = await session.get(Tenant, tenant_id)
            if not tenant:
                return None
            for k, v in updates.items():
                setattr(tenant, k, v)
            await session.commit()
        await self._sync_tenant_to_redis(tenant_id, tenant)
        return await self.get_team(tenant_id)

    async def set_blocked_topics(self, tenant_id: int, topics: list[str]) -> None:
        async with self.Session() as session:
            await session.execute(
                update(Tenant).where(Tenant.tenant_id == tenant_id).values(blocked_topics=topics),
            )
            await session.commit()
        await self.r.hset(f"tenant:{tenant_id}", "blocked_topics", json.dumps(topics))

    async def get_blocked_topics(self, tenant_id: int) -> list[str]:
        async with self.Session() as session:
            result = await session.execute(
                select(Tenant.blocked_topics).where(Tenant.tenant_id == tenant_id),
            )
            topics = result.scalar_one_or_none()
        if topics is None:
            return []
        return json.loads(topics) if isinstance(topics, str) else topics

    async def reset_budget(self, tenant_id: int) -> dict:
        await self.r.hset(f"bud:{tenant_id}", mapping={"tok_used": "0", "inr_used_micro": "0"})
        return {"tenant_id": tenant_id, "tok_used": 0, "inr_used_micro": 0}

    # ── API keys ──────────────────────────────────────────────────────

    async def issue_key(self, tenant_id: int, rpm: int = 60, created_by: str = "") -> dict:
        api_key = generate_api_key(tenant_id)
        key_id = f"key_{secrets.token_hex(8)}"
        hashed = hash_key(api_key)
        async with self.Session() as session:
            session.add(ApiKey(
                tenant_id=tenant_id, key_id=key_id, key_hash=hashed,
                rpm=rpm, created_by=_int_or_none(created_by),
            ))
            await session.commit()
        await self.r.hset(KEY_PREFIX + hashed, mapping={
            "key_id": key_id, "tenant_id": str(tenant_id),
            "rpm": str(rpm), "status": "active",
            "created_by": created_by, "created_at": str(int(time.time())),
        })
        return {"key_id": key_id, "api_key": api_key, "tenant_id": tenant_id, "rpm": rpm}

    async def list_keys(self, tenant_id: int) -> list[dict]:
        async with self.Session() as session:
            result = await session.execute(
                select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.created_at),
            )
            keys = result.scalars().all()
        return [{
            "key_id": k.key_id, "tenant_id": k.tenant_id,
            "rpm": k.rpm,
            "status": "revoked" if k.revoked_at else "active",
            "created_by": str(k.created_by) if k.created_by else "",
            "created_at": int(k.created_at.timestamp()),
        } for k in keys]

    async def active_keys_created_by(self, user_id: str) -> list[dict]:
        uid = _int_or_none(user_id)
        if uid is None:
            return []
        async with self.Session() as session:
            result = await session.execute(
                select(ApiKey).where(ApiKey.created_by == uid, ApiKey.revoked_at.is_(None)),
            )
            keys = result.scalars().all()
        return [{
            "key_id": k.key_id, "tenant_id": k.tenant_id,
            "rpm": k.rpm, "status": "active",
            "created_by": str(k.created_by) if k.created_by else "",
            "created_at": int(k.created_at.timestamp()),
        } for k in keys]

    async def revoke_key(self, tenant_id: int, key_id: str) -> bool:
        async with self.Session() as session:
            result = await session.execute(
                select(ApiKey).where(
                    ApiKey.tenant_id == tenant_id, ApiKey.key_id == key_id,
                    ApiKey.revoked_at.is_(None),
                ),
            )
            key = result.scalar_one_or_none()
            if not key:
                return False
            await session.execute(
                update(ApiKey).where(
                    ApiKey.tenant_id == tenant_id, ApiKey.key_id == key_id,
                ).values(revoked_at=func.now()),
            )
            await session.commit()
            key_hash = key.key_hash
        await self.r.hset(KEY_PREFIX + key_hash, "status", "revoked")
        return True

    # ── Pricing ───────────────────────────────────────────────────────

    async def set_pricing(self, model: str, in_micro_per_1k: int, out_micro_per_1k: int) -> dict:
        async with self.Session() as session:
            existing = await session.get(ModelPrice, model)
            if existing:
                existing.in_micro_per_1k = in_micro_per_1k
                existing.out_micro_per_1k = out_micro_per_1k
                await session.execute(
                    update(ModelPrice).where(ModelPrice.model == model).values(updated_at=func.now()),
                )
            else:
                session.add(ModelPrice(
                    model=model, in_micro_per_1k=in_micro_per_1k,
                    out_micro_per_1k=out_micro_per_1k,
                ))
            await session.commit()
        await self.r.hset(f"price:{model}", mapping={
            "in_micro_per_1k": str(in_micro_per_1k),
            "out_micro_per_1k": str(out_micro_per_1k),
        })
        return {"model": model, "in_micro_per_1k": in_micro_per_1k, "out_micro_per_1k": out_micro_per_1k}

    async def list_pricing(self) -> list[dict]:
        async with self.Session() as session:
            result = await session.execute(select(ModelPrice).order_by(ModelPrice.model))
            prices = result.scalars().all()
        return [{"model": p.model, "in_micro_per_1k": p.in_micro_per_1k,
                 "out_micro_per_1k": p.out_micro_per_1k} for p in prices]

    # ── Prompts ───────────────────────────────────────────────────────

    async def create_prompt(self, tenant_id: int, prompt_id: str, name: str, template: str) -> dict:
        async with self.Session() as session:
            async with session.begin():
                await session.execute(text("SET CONSTRAINTS active_version_exists DEFERRED"))
                session.add(Prompt(tenant_id=tenant_id, prompt_id=prompt_id, name=name, active_version=1))
                session.add(PromptVersion(tenant_id=tenant_id, prompt_id=prompt_id, version=1, template=template))
        return {"prompt_id": prompt_id, "name": name, "version": 1,
                "active_version": 1, "latest_version": 1}

    async def get_prompt(self, tenant_id: int, prompt_id: str) -> dict | None:
        async with self.Session() as session:
            prompt = (await session.execute(
                select(Prompt).where(Prompt.tenant_id == tenant_id, Prompt.prompt_id == prompt_id),
            )).scalar_one_or_none()
            if not prompt:
                return None
            latest_v = (await session.execute(
                select(func.max(PromptVersion.version)).where(
                    PromptVersion.tenant_id == tenant_id, PromptVersion.prompt_id == prompt_id,
                ),
            )).scalar_one() or prompt.active_version
            v = (await session.execute(
                select(PromptVersion).where(
                    PromptVersion.tenant_id == tenant_id, PromptVersion.prompt_id == prompt_id,
                    PromptVersion.version == prompt.active_version,
                ),
            )).scalar_one_or_none()
        return {
            "prompt_id": prompt_id, "name": prompt.name,
            "template": v.template if v else "",
            "active_version": prompt.active_version,
            "latest_version": latest_v,
            "version": prompt.active_version,
            "created_at": int(prompt.created_at.timestamp()),
            "updated_at": int(v.created_at.timestamp()) if v else 0,
        }

    async def get_prompt_version(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        async with self.Session() as session:
            pv = (await session.execute(
                select(PromptVersion).where(
                    PromptVersion.tenant_id == tenant_id, PromptVersion.prompt_id == prompt_id,
                    PromptVersion.version == version,
                ),
            )).scalar_one_or_none()
        if not pv:
            return None
        return {"prompt_id": prompt_id, "version": version, "template": pv.template,
                "created_at": int(pv.created_at.timestamp())}

    async def list_prompt_versions(self, tenant_id: int, prompt_id: str) -> list[dict]:
        async with self.Session() as session:
            result = await session.execute(
                select(PromptVersion).where(
                    PromptVersion.tenant_id == tenant_id, PromptVersion.prompt_id == prompt_id,
                ).order_by(PromptVersion.version),
            )
            pvs = result.scalars().all()
        return [{"version": pv.version, "template": pv.template,
                 "created_at": int(pv.created_at.timestamp())} for pv in pvs]

    async def list_prompts(self, tenant_id: int) -> list[dict]:
        async with self.Session() as session:
            result = await session.execute(
                select(Prompt.prompt_id).where(Prompt.tenant_id == tenant_id).order_by(Prompt.prompt_id),
            )
            pids = result.scalars().all()
        return [p for pid in pids if (p := await self.get_prompt(tenant_id, pid))]

    async def update_prompt(self, tenant_id: int, prompt_id: str, template: str) -> dict | None:
        async with self.Session() as session:
            async with session.begin():
                latest = (await session.execute(
                    select(func.max(PromptVersion.version)).where(
                        PromptVersion.tenant_id == tenant_id, PromptVersion.prompt_id == prompt_id,
                    ),
                )).scalar_one_or_none()
                if latest is None:
                    return None
                new_v = latest + 1
                session.add(PromptVersion(
                    tenant_id=tenant_id, prompt_id=prompt_id,
                    version=new_v, template=template,
                ))
                await session.execute(
                    update(Prompt).where(
                        Prompt.tenant_id == tenant_id, Prompt.prompt_id == prompt_id,
                    ).values(active_version=new_v),
                )
        return await self.get_prompt(tenant_id, prompt_id)

    async def promote_prompt(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        async with self.Session() as session:
            exists = (await session.execute(
                select(PromptVersion.version).where(
                    PromptVersion.tenant_id == tenant_id, PromptVersion.prompt_id == prompt_id,
                    PromptVersion.version == version,
                ),
            )).scalar_one_or_none()
            if exists is None:
                return None
            await session.execute(
                update(Prompt).where(
                    Prompt.tenant_id == tenant_id, Prompt.prompt_id == prompt_id,
                ).values(active_version=version),
            )
            await session.commit()
        return await self.get_prompt(tenant_id, prompt_id)

    async def render_prompt(self, tenant_id: int, prompt_id: str, variables: dict, version: int | None = None) -> str | None:
        async with self.Session() as session:
            if version is None:
                version = (await session.execute(
                    select(Prompt.active_version).where(
                        Prompt.tenant_id == tenant_id, Prompt.prompt_id == prompt_id,
                    ),
                )).scalar_one_or_none()
            if version is None:
                return None
            template = (await session.execute(
                select(PromptVersion.template).where(
                    PromptVersion.tenant_id == tenant_id, PromptVersion.prompt_id == prompt_id,
                    PromptVersion.version == version,
                ),
            )).scalar_one_or_none()
        if template is None:
            return None
        for key, val in variables.items():
            template = template.replace("{{" + key + "}}", str(val))
        return template

    # ── Datasets ──────────────────────────────────────────────────────

    async def create_dataset(self, tenant_id: int, dataset_id: str, name: str, prompt_id: str, cases: list[dict]) -> dict:
        async with self.Session() as session:
            async with session.begin():
                session.add(Dataset(tenant_id=tenant_id, dataset_id=dataset_id, name=name, prompt_id=prompt_id))
                for idx, c in enumerate(cases):
                    session.add(DatasetCase(
                        tenant_id=tenant_id, dataset_id=dataset_id, case_index=idx,
                        variables=c.get("variables", c),
                        expected=c.get("expected", ""),
                    ))
        return {"dataset_id": dataset_id, "name": name, "prompt_id": prompt_id, "case_count": len(cases)}

    async def get_dataset(self, tenant_id: int, dataset_id: str) -> dict | None:
        async with self.Session() as session:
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
            "created_at": int(ds.created_at.timestamp()),
        }

    async def list_datasets(self, tenant_id: int) -> list[dict]:
        async with self.Session() as session:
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
            "case_count": r.case_count, "created_at": int(r.created_at.timestamp()),
        } for r in rows]

    # ── Eval runs ─────────────────────────────────────────────────────

    async def create_eval_run(self, tenant_id: int, run_id: str, prompt_id: str, dataset_id: str,
                              versions: list[int], models: list[str]) -> dict:
        async with self.Session() as session:
            session.add(EvalRun(
                tenant_id=tenant_id, run_id=run_id, prompt_id=prompt_id,
                dataset_id=dataset_id, versions=versions, models=models,
            ))
            await session.commit()
        return {
            "run_id": run_id, "prompt_id": prompt_id, "dataset_id": dataset_id,
            "versions": versions, "models": models, "status": "running",
        }

    async def append_eval_result(self, tenant_id: int, run_id: str, result: dict) -> None:
        async with self.Session() as session:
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

    async def finish_eval_run(self, tenant_id: int, run_id: str, status: str = "completed") -> None:
        async with self.Session() as session:
            await session.execute(
                update(EvalRun).where(
                    EvalRun.tenant_id == tenant_id, EvalRun.run_id == run_id,
                ).values(status=status, finished_at=func.now()),
            )
            await session.commit()

    async def get_eval_run(self, tenant_id: int, run_id: str) -> dict | None:
        async with self.Session() as session:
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
        results = []
        for r in result_rows:
            d: dict = {
                "case_index": r.case_index, "version": r.version, "model": r.model,
                "output": r.output or "", "accuracy": r.accuracy,
                "safety_score": r.safety_score,
                "truthfulness_score": r.truthfulness_score,
                "judge_score": r.judge_score,
                "latency_ms": r.latency_ms or 0,
                "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
            }
            if r.error:
                d["error"] = r.error
            results.append(d)
        return {
            "run_id": run_id, "prompt_id": run.prompt_id, "dataset_id": run.dataset_id,
            "versions": list(run.versions), "models": list(run.models),
            "status": run.status,
            "created_at": int(run.created_at.timestamp()),
            "finished_at": int(run.finished_at.timestamp()) if run.finished_at else 0,
            "results": results,
        }

    async def list_eval_runs(self, tenant_id: int) -> list[dict]:
        async with self.Session() as session:
            result = await session.execute(
                select(EvalRun).where(EvalRun.tenant_id == tenant_id)
                .order_by(EvalRun.created_at.desc()).limit(50),
            )
            runs = result.scalars().all()
        return [{
            "run_id": r.run_id, "prompt_id": r.prompt_id, "dataset_id": r.dataset_id,
            "versions": list(r.versions), "models": list(r.models),
            "status": r.status, "created_at": int(r.created_at.timestamp()),
        } for r in runs]

    # ── Traces and dashboard (still Redis streams) ────────────────────

    async def tenants_in(self, tenant_id: int) -> list[int]:
        if tenant_id != PLATFORM:
            return [tenant_id]
        async with self.Session() as session:
            result = await session.execute(
                select(Tenant.tenant_id).where(Tenant.tenant_id > 0).order_by(Tenant.tenant_id),
            )
            tids = result.scalars().all()
        return [PLATFORM, *tids]

    async def _trace_events(self, tenant_id: int, count: int | None = None, since_ms: int = 0) -> list[tuple[str, dict]]:
        async with self.r.pipeline(transaction=False) as pipe:
            for tid in await self.tenants_in(tenant_id):
                pipe.xrevrange(key("trace.events", tid), min=since_ms or "-", count=count)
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
                pipe.xlen(key("trace.events", tid))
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
            return {"p50": round(percentile(arr, 50), 1), "p95": round(percentile(arr, 95), 1),
                    "p99": round(percentile(arr, 99), 1)}

        team_summary = {tid: {
            "requests": t["requests"], "errors": t["errors"],
            "error_rate": round(t["errors"] / t["requests"] * 100, 1) if t["requests"] else 0,
            "tokens": t["tokens"], "latency": summarize_latencies(t["latencies"]),
        } for tid, t in per_team.items()}

        provider_summary = {pid: {
            "requests": p["requests"], "errors": p["errors"],
            "error_rate": round(p["errors"] / p["requests"] * 100, 1) if p["requests"] else 0,
            "latency": summarize_latencies(p["latencies"]),
        } for pid, p in per_provider.items()}

        timeline = [{"ts": bucket_ts, "requests": b["requests"], "errors": b["errors"],
                      "p50": round(percentile(b["latencies"], 50), 1),
                      "p95": round(percentile(b["latencies"], 95), 1)}
                     for bucket_ts, b in sorted(time_buckets.items())]

        return {
            "window_seconds": window_seconds, "total_requests": total, "total_errors": errors,
            "error_rate": round(errors / total * 100, 1) if total else 0,
            "latency": summarize_latencies(latencies),
            "by_team": team_summary, "by_provider": provider_summary,
            "by_model": per_model, "timeline": timeline,
        }

    # ── Server metadata ──────────────────────────────────────────────

    async def get_meta(self, key: str) -> str | None:
        async with self.Session() as session:
            result = await session.execute(select(ServerMeta.value).where(ServerMeta.key == key))
            return result.scalar_one_or_none()

    async def set_meta(self, key: str, value: str) -> None:
        async with self.Session() as session:
            existing = await session.get(ServerMeta, key)
            if existing:
                existing.value = value
            else:
                session.add(ServerMeta(key=key, value=value))
            await session.commit()

    # ── Redis sync helpers ────────────────────────────────────────────

    async def _sync_tenant_to_redis(self, tenant_id: int, tenant: Tenant) -> None:
        bt = tenant.blocked_topics
        if not isinstance(bt, str):
            bt = json.dumps(bt)
        await self.r.hset(f"tenant:{tenant_id}", mapping={
            "tenant_id": str(tenant_id), "status": tenant.status,
            "tok_limit": str(tenant.tok_limit), "inr_limit_micro": str(tenant.inr_limit_micro),
            "routing_policy": tenant.routing_policy, "budget_policy": tenant.budget_policy,
            "blocked_topics": bt,
        })
        await self.r.hset("tenants", str(tenant_id), tenant.name)

    async def sync_all_to_redis(self) -> None:
        async with self.Session() as session:
            tenants = (await session.execute(
                select(Tenant).where(Tenant.tenant_id > 0),
            )).scalars().all()
            keys = (await session.execute(
                select(ApiKey).where(ApiKey.revoked_at.is_(None)),
            )).scalars().all()
            prices = (await session.execute(select(ModelPrice))).scalars().all()
        for tenant in tenants:
            await self._sync_tenant_to_redis(tenant.tenant_id, tenant)
        for k in keys:
            await self.r.hset(KEY_PREFIX + k.key_hash, mapping={
                "key_id": k.key_id, "tenant_id": str(k.tenant_id),
                "rpm": str(k.rpm), "status": "active",
                "created_by": str(k.created_by) if k.created_by else "",
                "created_at": str(int(k.created_at.timestamp())),
            })
        for p in prices:
            await self.r.hset(f"price:{p.model}", mapping={
                "in_micro_per_1k": str(p.in_micro_per_1k),
                "out_micro_per_1k": str(p.out_micro_per_1k),
            })

    # ── A/B experiments ──────────────────────────────────────────────

    async def create_experiment(
        self, tenant_id: int, experiment_id: str, name: str,
        traffic_pct: int, variant_a: dict, variant_b: dict,
    ) -> dict:
        from .models import AbExperiment
        async with self.Session() as session:
            exp = AbExperiment(
                tenant_id=tenant_id, experiment_id=experiment_id, name=name,
                traffic_pct=traffic_pct, variant_a=variant_a, variant_b=variant_b,
            )
            session.add(exp)
            await session.commit()
            await session.refresh(exp)
            return self._exp_dict(exp)

    async def list_experiments(self, tenant_id: int) -> list[dict]:
        from .models import AbExperiment
        async with self.Session() as session:
            q = select(AbExperiment).where(AbExperiment.tenant_id == tenant_id)
            rows = (await session.execute(q)).scalars().all()
            return [self._exp_dict(e) for e in rows]

    async def get_experiment(self, tenant_id: int, experiment_id: str) -> dict | None:
        from .models import AbExperiment
        async with self.Session() as session:
            q = select(AbExperiment).where(
                AbExperiment.tenant_id == tenant_id,
                AbExperiment.experiment_id == experiment_id,
            )
            exp = (await session.execute(q)).scalar_one_or_none()
            return self._exp_dict(exp) if exp else None

    async def update_experiment(self, tenant_id: int, experiment_id: str, **fields) -> dict | None:
        from .models import AbExperiment
        async with self.Session() as session:
            q = select(AbExperiment).where(
                AbExperiment.tenant_id == tenant_id,
                AbExperiment.experiment_id == experiment_id,
            )
            exp = (await session.execute(q)).scalar_one_or_none()
            if not exp:
                return None
            for k, v in fields.items():
                if v is not None and hasattr(exp, k):
                    setattr(exp, k, v)
            await session.commit()
            await session.refresh(exp)
            return self._exp_dict(exp)

    async def experiment_metrics(self, tenant_id: int, experiment_id: str) -> dict:
        async with self.Session() as session:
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
        from .models import MockOrder
        async with self.Session() as session:
            q = select(MockOrder).where(
                MockOrder.tenant_id == tenant_id,
                MockOrder.order_id == order_id,
            )
            order = (await session.execute(q)).scalar_one_or_none()
            if not order:
                return None
            return self._order_dict(order)

    async def list_orders(self, tenant_id: int, status: str | None = None, limit: int = 20) -> list[dict]:
        from .models import MockOrder
        async with self.Session() as session:
            q = select(MockOrder).where(MockOrder.tenant_id == tenant_id)
            if status:
                q = q.where(MockOrder.status == status)
            q = q.order_by(MockOrder.ordered_at.desc()).limit(limit)
            rows = (await session.execute(q)).scalars().all()
            return [self._order_dict(o) for o in rows]

    @staticmethod
    def _order_dict(order) -> dict:
        return {
            "order_id": order.order_id, "customer": order.customer,
            "product": order.product, "amount_inr": order.amount_inr,
            "status": order.status,
            "ordered_at": order.ordered_at.isoformat() if order.ordered_at else None,
        }

    @staticmethod
    def _exp_dict(exp) -> dict:
        return {
            "tenant_id": exp.tenant_id, "experiment_id": exp.experiment_id,
            "name": exp.name, "status": exp.status, "traffic_pct": exp.traffic_pct,
            "variant_a": exp.variant_a, "variant_b": exp.variant_b,
            "created_at": exp.created_at.isoformat() if exp.created_at else None,
            "updated_at": exp.updated_at.isoformat() if exp.updated_at else None,
        }
