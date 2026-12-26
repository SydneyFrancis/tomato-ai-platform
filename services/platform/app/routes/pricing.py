from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..auth import require_platform_admin, require_tenant
from ..deps import get_prices, get_users
from ..roles import READ, Session
from ..stores import PriceStore, UserStore

router = APIRouter(prefix="/api/pricing", tags=["pricing"])


class SetPrice(BaseModel):
    in_micro_per_1k: int
    out_micro_per_1k: int


@router.get("")
async def list_pricing(_=Depends(require_tenant(READ)), prices: PriceStore = Depends(get_prices)):
    return await prices.list_pricing()


@router.put("/{model}")
async def set_pricing(
    model: str,
    body: SetPrice,
    session: Session = Depends(require_platform_admin),
    prices: PriceStore = Depends(get_prices),
    users: UserStore = Depends(get_users),
):
    price = await prices.set_pricing(model, body.in_micro_per_1k, body.out_micro_per_1k)
    await users.audit(session.user_id, "price.set", target=model)
    return price
