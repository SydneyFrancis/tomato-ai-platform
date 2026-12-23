from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_tenant
from ..deps import get_store
from ..pg_store import Store
from ..roles import READ, WRITE, Session

router = APIRouter(prefix="/api/datasets", tags=["datasets"])


class CreateDataset(BaseModel):
    dataset_id: str
    name: str
    prompt_id: str
    cases: list[dict]


@router.post("")
async def create_dataset(body: CreateDataset, session: Session = Depends(require_tenant(WRITE)), store: Store = Depends(get_store)):
    return await store.create_dataset(session.tenant_id, body.dataset_id, body.name, body.prompt_id, body.cases)


@router.get("")
async def list_datasets(session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    return await store.list_datasets(session.tenant_id)


@router.get("/{dataset_id}")
async def get_dataset(dataset_id: str, session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    ds = await store.get_dataset(session.tenant_id, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return ds
