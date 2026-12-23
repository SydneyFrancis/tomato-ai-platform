from __future__ import annotations

import asyncio
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_tenant
from ..config import Settings
from ..deps import get_settings, get_store
from ..eval_runner import run_eval
from ..pg_store import Store
from ..roles import READ, WRITE, Session

router = APIRouter(prefix="/api/eval-runs", tags=["eval-runs"])


class CreateEvalRun(BaseModel):
    prompt_id: str
    dataset_id: str
    versions: list[int]
    models: list[str]
    api_key: str
    judge_model: str | None = None


@router.post("")
async def start_eval_run(
    body: CreateEvalRun,
    session: Session = Depends(require_tenant(WRITE)),
    store: Store = Depends(get_store),
    settings: Settings = Depends(get_settings),
):
    if len(body.versions) < 1:
        raise HTTPException(400, "At least one version required")
    if len(body.models) < 1:
        raise HTTPException(400, "At least one model required")

    ds = await store.get_dataset(session.tenant_id, body.dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")

    prompt = await store.get_prompt(session.tenant_id, body.prompt_id)
    if not prompt:
        raise HTTPException(404, "Prompt not found")

    run_id = f"run_{secrets.token_hex(8)}"
    run = await store.create_eval_run(
        session.tenant_id, run_id, body.prompt_id, body.dataset_id, body.versions, body.models,
    )
    asyncio.create_task(run_eval(
        store, session.tenant_id, run_id, body.prompt_id, body.dataset_id,
        body.versions, body.models, body.api_key, settings.gateway_url,
        body.judge_model,
    ))
    return run


@router.get("")
async def list_eval_runs(session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    return await store.list_eval_runs(session.tenant_id)


@router.get("/{run_id}")
async def get_eval_run(run_id: str, session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    run = await store.get_eval_run(session.tenant_id, run_id)
    if not run:
        raise HTTPException(404, "Eval run not found")
    return run


@router.get("/{run_id}/summary")
async def eval_run_summary(run_id: str, session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    run = await store.get_eval_run(session.tenant_id, run_id)
    if not run:
        raise HTTPException(404, "Eval run not found")

    results = run["results"]
    summary: dict = {}
    for r in results:
        if "error" in r:
            continue
        key = f"v{r['version']}_{r['model']}"
        if key not in summary:
            summary[key] = {
                "version": r["version"],
                "model": r["model"],
                "count": 0,
                "total_accuracy": 0.0,
                "total_safety": 0.0,
                "total_truthfulness": 0.0,
                "total_judge": 0.0,
                "total_latency": 0.0,
                "total_tokens": 0,
                "n_accuracy": 0,
                "n_safety": 0,
                "n_truthfulness": 0,
                "n_judge": 0,
            }
        s = summary[key]
        s["count"] += 1
        if r.get("accuracy") is not None:
            s["total_accuracy"] += r["accuracy"]
            s["n_accuracy"] += 1
        if r.get("safety_score") is not None:
            s["total_safety"] += r["safety_score"]
            s["n_safety"] += 1
        if r.get("truthfulness_score") is not None:
            s["total_truthfulness"] += r["truthfulness_score"]
            s["n_truthfulness"] += 1
        if r.get("judge_score") is not None:
            s["total_judge"] += r["judge_score"]
            s["n_judge"] += 1
        s["total_latency"] += r.get("latency_ms", 0)
        s["total_tokens"] += r.get("total_tokens", 0)

    table = []
    for key, s in sorted(summary.items()):
        n = s["count"]
        table.append({
            "version": s["version"],
            "model": s["model"],
            "cases": n,
            "avg_accuracy": round(s["total_accuracy"] / s["n_accuracy"], 3) if s["n_accuracy"] else None,
            "avg_safety": round(s["total_safety"] / s["n_safety"], 3) if s["n_safety"] else None,
            "avg_truthfulness": round(s["total_truthfulness"] / s["n_truthfulness"], 3) if s["n_truthfulness"] else None,
            "avg_judge_score": round(s["total_judge"] / s["n_judge"], 3) if s["n_judge"] else None,
            "avg_latency_ms": round(s["total_latency"] / n, 1) if n else 0,
            "total_tokens": s["total_tokens"],
        })

    return {
        "run_id": run_id,
        "status": run["status"],
        "prompt_id": run["prompt_id"],
        "dataset_id": run["dataset_id"],
        "summary": table,
    }
