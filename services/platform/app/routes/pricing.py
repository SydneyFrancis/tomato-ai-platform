from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..auth import require_platform_admin, require_tenant
from ..deps import get_store, get_users
from ..pg_store import Store
from ..pg_user_store import UserStore
from ..roles import READ, Session

router = APIRouter(prefix="/api/pricing", tags=["pricing"])


class SetPrice(BaseModel):
    in_micro_per_1k: int
    out_micro_per_1k: int


@router.get("")
async def list_pricing(_=Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    return await store.list_pricing()


@router.put("/{model}")
async def set_pricing(
    model: str,
    body: SetPrice,
    session: Session = Depends(require_platform_admin),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    price = await store.set_pricing(model, body.in_micro_per_1k, body.out_micro_per_1k)
    await users.audit(session.user_id, "price.set", target=model)
    return price
