"""A/B experiments between two models, and what their requests looked like."""

from __future__ import annotations

from sqlalchemy import ColumnElement, select, text

from ..models import AbExperiment
from .base import SqlStore


def _is_experiment(tenant_id: int, experiment_id: str) -> ColumnElement[bool]:
    return (AbExperiment.tenant_id == tenant_id) & (AbExperiment.experiment_id == experiment_id)


def _exp_dict(exp: AbExperiment) -> dict:
    return {
        "tenant_id": exp.tenant_id, "experiment_id": exp.experiment_id,
        "name": exp.name, "status": exp.status, "traffic_pct": exp.traffic_pct,
        "variant_a": exp.variant_a, "variant_b": exp.variant_b,
        "created_at": exp.created_at.isoformat(), "updated_at": exp.updated_at.isoformat(),
    }


class ExperimentStore(SqlStore):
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
