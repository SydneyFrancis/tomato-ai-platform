import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import require_team
from ..deps import get_experiments, or_404
from ..roles import MANAGE, READ
from ..stores import ExperimentStore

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
    experiments: ExperimentStore = Depends(get_experiments),
):
    return await experiments.list_experiments(tenant_id)


@router.post("")
async def create_experiment(
    tenant_id: int,
    body: CreateExperiment,
    _=Depends(require_team(MANAGE)),
    experiments: ExperimentStore = Depends(get_experiments),
):
    eid = str(uuid.uuid4())[:8]
    return await experiments.create_experiment(tenant_id, eid, **body.model_dump())


@router.get("/{experiment_id}")
async def get_experiment(
    tenant_id: int,
    experiment_id: str,
    _=Depends(require_team(READ)),
    experiments: ExperimentStore = Depends(get_experiments),
):
    return or_404(await experiments.get_experiment(tenant_id, experiment_id), "Experiment not found")


@router.patch("/{experiment_id}")
async def update_experiment(
    tenant_id: int,
    experiment_id: str,
    body: UpdateExperiment,
    _=Depends(require_team(MANAGE)),
    experiments: ExperimentStore = Depends(get_experiments),
):
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(400, "No fields to update")
    return or_404(await experiments.update_experiment(tenant_id, experiment_id, **updates), "Experiment not found")


@router.get("/{experiment_id}/metrics")
async def experiment_metrics(
    tenant_id: int,
    experiment_id: str,
    _=Depends(require_team(READ)),
    experiments: ExperimentStore = Depends(get_experiments),
):
    exp = or_404(await experiments.get_experiment(tenant_id, experiment_id), "Experiment not found")
    metrics = await experiments.experiment_metrics(tenant_id, experiment_id)
    return {"experiment": exp, "metrics": metrics}
