"""Datasets, and the runs that score prompts and models on them."""

from __future__ import annotations

import json

from sqlalchemy import func, select, update

from ..models import Dataset, DatasetCase, EvalResult, EvalRun
from .base import SqlStore, seconds

EVAL_RUNS_LISTED = 50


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


class EvalStore(SqlStore):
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
            "created_at": seconds(ds.created_at),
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
            "case_count": r.case_count, "created_at": seconds(r.created_at),
        } for r in rows]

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
            "created_at": seconds(run.created_at),
            "finished_at": seconds(run.finished_at) if run.finished_at else 0,
            "error": run.error,
            "results": [_result_dict(r) for r in result_rows],
        }

    async def list_eval_runs(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(EvalRun).where(EvalRun.tenant_id == tenant_id)
                .order_by(EvalRun.created_at.desc()).limit(EVAL_RUNS_LISTED),
            )
            return [{**_run_dict(r), "created_at": seconds(r.created_at)} for r in result.scalars()]
