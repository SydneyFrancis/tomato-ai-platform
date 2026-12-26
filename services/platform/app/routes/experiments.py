import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import require_team
from ..deps import get_store
from ..roles import MANAGE, READ, Session
from ..store import Store

router = APIRouter(prefix="/api/teams/{tenant_id}/experiments", tags=["experiments"])


class CreateExperiment(BaseModel):
    name: str
    traffic_pct: int = Field(50, ge=1, le=99)
    variant_a: dict = Field(default_factory=dict)
    variant_b: dict = Field(default_factory=dict)


class UpdateExperiment(BaseModel):
    name: str | None = None
    status: str | None = None
    traffic_pct: int | None = Field(None, ge=1, le=99)
    variant_a: dict | None = None
    variant_b: dict | None = None


@router.get("")
async def list_experiments(
    tenant_id: int,
    _=Depends(require_team(READ)),
    store: Store = Depends(get_store),
):
    return await store.list_experiments(tenant_id)


@router.post("")
async def create_experiment(
    tenant_id: int,
    body: CreateExperiment,
    _=Depends(require_team(MANAGE)),
    store: Store = Depends(get_store),
):
    eid = str(uuid.uuid4())[:8]
    return await store.create_experiment(
        tenant_id, eid, body.name, body.traffic_pct, body.variant_a, body.variant_b,
    )


@router.get("/{experiment_id}")
async def get_experiment(
    tenant_id: int,
    experiment_id: str,
    _=Depends(require_team(READ)),
    store: Store = Depends(get_store),
):
    exp = await store.get_experiment(tenant_id, experiment_id)
    if not exp:
        raise HTTPException(404, "Experiment not found")
    return exp


@router.patch("/{experiment_id}")
async def update_experiment(
    tenant_id: int,
    experiment_id: str,
    body: UpdateExperiment,
    _=Depends(require_team(MANAGE)),
    store: Store = Depends(get_store),
):
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(400, "No fields to update")
    exp = await store.update_experiment(tenant_id, experiment_id, **updates)
    if not exp:
        raise HTTPException(404, "Experiment not found")
    return exp


@router.get("/{experiment_id}/metrics")
async def experiment_metrics(
    tenant_id: int,
    experiment_id: str,
    _=Depends(require_team(READ)),
    store: Store = Depends(get_store),
):
    exp = await store.get_experiment(tenant_id, experiment_id)
    if not exp:
        raise HTTPException(404, "Experiment not found")
    metrics = await store.experiment_metrics(tenant_id, experiment_id)
    return {"experiment": exp, "metrics": metrics}
