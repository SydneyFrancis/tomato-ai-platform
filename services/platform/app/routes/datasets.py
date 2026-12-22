from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_admin

router = APIRouter(prefix="/api/datasets", tags=["datasets"])


class CreateDataset(BaseModel):
    dataset_id: str
    name: str
    prompt_id: str
    cases: list[dict]


@router.post("")
async def create_dataset(body: CreateDataset, _=Depends(require_admin)):
    from ..main import store
    return await store.create_dataset(body.dataset_id, body.name, body.prompt_id, body.cases)


@router.get("")
async def list_datasets(_=Depends(require_admin)):
    from ..main import store
    return await store.list_datasets()


@router.get("/{dataset_id}")
async def get_dataset(dataset_id: str, _=Depends(require_admin)):
    from ..main import store
    ds = await store.get_dataset(dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return ds
