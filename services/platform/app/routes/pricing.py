from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..auth import require_admin

router = APIRouter(prefix="/api/pricing", tags=["pricing"])


class SetPrice(BaseModel):
    in_micro_per_1k: int
    out_micro_per_1k: int


@router.get("")
async def list_pricing(_=Depends(require_admin)):
    from ..main import store
    return await store.list_pricing()


@router.put("/{model}")
async def set_pricing(model: str, body: SetPrice, _=Depends(require_admin)):
    from ..main import store
    return await store.set_pricing(model, body.in_micro_per_1k, body.out_micro_per_1k)
