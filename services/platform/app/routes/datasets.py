from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..auth import require_tenant
from ..deps import get_evals, or_404
from ..roles import READ, WRITE, Session
from ..stores import EvalStore

router = APIRouter(prefix="/api/datasets", tags=["datasets"])


class CreateDataset(BaseModel):
    dataset_id: str
    name: str
    prompt_id: str
    cases: list[dict]


@router.post("")
async def create_dataset(body: CreateDataset, session: Session = Depends(require_tenant(WRITE)), evals: EvalStore = Depends(get_evals)):
    return await evals.create_dataset(session.tenant_id, body.dataset_id, body.name, body.prompt_id, body.cases)


@router.get("")
async def list_datasets(session: Session = Depends(require_tenant(READ)), evals: EvalStore = Depends(get_evals)):
    return await evals.list_datasets(session.tenant_id)


@router.get("/{dataset_id}")
async def get_dataset(dataset_id: str, session: Session = Depends(require_tenant(READ)), evals: EvalStore = Depends(get_evals)):
    return or_404(await evals.get_dataset(session.tenant_id, dataset_id), "Dataset not found")
