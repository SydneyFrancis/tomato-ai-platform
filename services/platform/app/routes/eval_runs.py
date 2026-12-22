from __future__ import annotations

import asyncio
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_admin

router = APIRouter(prefix="/api/eval-runs", tags=["eval-runs"])


class CreateEvalRun(BaseModel):
    prompt_id: str
    dataset_id: str
    versions: list[int]
    models: list[str]
    api_key: str
    gateway_url: str = "http://gateway:8080"
    judge_model: str | None = None


@router.post("")
async def start_eval_run(body: CreateEvalRun, _=Depends(require_admin)):
    from ..main import store
    from ..eval_runner import run_eval

    if len(body.versions) < 1:
        raise HTTPException(400, "At least one version required")
    if len(body.models) < 1:
        raise HTTPException(400, "At least one model required")

    ds = await store.get_dataset(body.dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")

    prompt = await store.get_prompt(body.prompt_id)
    if not prompt:
        raise HTTPException(404, "Prompt not found")

    run_id = f"run_{secrets.token_hex(8)}"
    run = await store.create_eval_run(
        run_id, body.prompt_id, body.dataset_id, body.versions, body.models,
    )
    asyncio.create_task(run_eval(
        store, run_id, body.prompt_id, body.dataset_id,
        body.versions, body.models, body.api_key, body.gateway_url,
        body.judge_model,
    ))
    return run


@router.get("")
async def list_eval_runs(_=Depends(require_admin)):
    from ..main import store
    return await store.list_eval_runs()


@router.get("/{run_id}")
async def get_eval_run(run_id: str, _=Depends(require_admin)):
    from ..main import store
    run = await store.get_eval_run(run_id)
    if not run:
        raise HTTPException(404, "Eval run not found")
    return run


@router.get("/{run_id}/summary")
async def eval_run_summary(run_id: str, _=Depends(require_admin)):
    from ..main import store
    run = await store.get_eval_run(run_id)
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
                "total_latency": 0.0,
                "total_tokens": 0,
                "errors": 0,
            }
        s = summary[key]
        s["count"] += 1
        if r.get("accuracy") is not None:
            s["total_accuracy"] += r["accuracy"]
        s["total_latency"] += r.get("latency_ms", 0)
        s["total_tokens"] += r.get("total_tokens", 0)

    table = []
    for key, s in sorted(summary.items()):
        n = s["count"]
        table.append({
            "version": s["version"],
            "model": s["model"],
            "cases": n,
            "avg_accuracy": round(s["total_accuracy"] / n, 3) if n else 0,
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
