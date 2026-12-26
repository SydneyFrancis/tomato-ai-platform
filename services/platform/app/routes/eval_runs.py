from __future__ import annotations

import asyncio
import math
import secrets
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException

from ..auth import require_tenant
from ..config import TOKENS_PER_PRICE, Settings
from ..deps import get_evals, get_prices, get_prompts, get_settings, or_404
from ..eval_runner import EvalSpec, run_eval
from ..roles import READ, WRITE, Session
from ..stores import EvalStore, PriceStore, PromptStore

router = APIRouter(prefix="/api/eval-runs", tags=["eval-runs"])

# asyncio keeps only weak references to tasks, so runs are held here until they finish.
_running: set[asyncio.Task] = set()


def _average(results: list[dict], name: str, digits: int) -> float | None:
    """The mean of the results that have this score."""
    values = [r[name] for r in results if r[name] is not None]
    return round(sum(values) / len(values), digits) if values else None


def _cost_micro(result: dict, price: dict) -> int:
    used = result["prompt_tokens"] * price["in_micro_per_1k"] + result["completion_tokens"] * price["out_micro_per_1k"]
    return math.ceil(used / TOKENS_PER_PRICE)


def _averages(results: list[dict], price: dict) -> dict:
    return {
        "cases": len(results),
        "avg_accuracy": _average(results, "accuracy", 3),
        "avg_safety": _average(results, "safety_score", 3),
        "avg_truthfulness": _average(results, "truthfulness_score", 3),
        "avg_judge_score": _average(results, "judge_score", 3),
        "avg_latency_ms": _average(results, "latency_ms", 1),
        "total_tokens": sum(r["prompt_tokens"] + r["completion_tokens"] for r in results),
        "cost_micro": sum(_cost_micro(r, price) for r in results),
    }


@router.post("")
async def start_eval_run(
    body: EvalSpec,
    session: Session = Depends(require_tenant(WRITE)),
    prompts: PromptStore = Depends(get_prompts),
    evals: EvalStore = Depends(get_evals),
    settings: Settings = Depends(get_settings),
):
    if not body.versions:
        raise HTTPException(400, "At least one version required")
    if not body.models:
        raise HTTPException(400, "At least one model required")

    or_404(await evals.get_dataset(session.tenant_id, body.dataset_id), "Dataset not found")
    or_404(await prompts.get_prompt(session.tenant_id, body.prompt_id), "Prompt not found")

    run_id = f"run_{secrets.token_hex(8)}"
    run = await evals.create_eval_run(
        session.tenant_id, run_id, body.prompt_id, body.dataset_id, body.versions, body.models,
    )
    task = asyncio.create_task(run_eval(prompts, evals, settings.gateway_url, session.tenant_id, run_id, body))
    _running.add(task)
    task.add_done_callback(_running.discard)
    return run


@router.get("")
async def list_eval_runs(session: Session = Depends(require_tenant(READ)), evals: EvalStore = Depends(get_evals)):
    return await evals.list_eval_runs(session.tenant_id)


@router.get("/{run_id}")
async def get_eval_run(run_id: str, session: Session = Depends(require_tenant(READ)), evals: EvalStore = Depends(get_evals)):
    return or_404(await evals.get_eval_run(session.tenant_id, run_id), "Eval run not found")


@router.get("/{run_id}/summary")
async def eval_run_summary(
    run_id: str,
    session: Session = Depends(require_tenant(READ)),
    evals: EvalStore = Depends(get_evals),
    prices: PriceStore = Depends(get_prices),
):
    run = or_404(await evals.get_eval_run(session.tenant_id, run_id), "Eval run not found")
    groups: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for result in run["results"]:
        if "error" not in result:
            groups[result["version"], result["model"]].append(result)
    return {
        "run_id": run_id,
        "status": run["status"],
        "prompt_id": run["prompt_id"],
        "dataset_id": run["dataset_id"],
        "summary": [
            {"version": version, "model": model, **_averages(results, await prices.price_of(model))}
            for (version, model), results in sorted(groups.items(), key=lambda g: f"v{g[0][0]}_{g[0][1]}")
        ],
    }
