from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..auth import require_platform_admin, require_team, require_tenant
from ..deps import get_refund_agent, get_store, get_users
from ..pg_store import Store
from ..pg_user_store import UserStore
from ..refund_agent import RefundAgent
from ..roles import ADMIN, READ, Session

router = APIRouter(prefix="/api/refunds", tags=["refunds"])


class ManualRefund(BaseModel):
    tokens: int
    reason: str = "manual"


@router.post("/scan")
async def scan_refunds(
    count: int = Query(200, ge=1, le=1000),
    session: Session = Depends(require_platform_admin),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
    refund_agent: RefundAgent = Depends(get_refund_agent),
):
    """Scan the newest traces of every team, up to count each."""
    refunds = []
    for tenant_id in await store.tenants_in(session.tenant_id):
        refunds += await refund_agent.scan_and_refund(tenant_id, count=count)
    await users.audit(session.user_id, "refund.scan", target=str(len(refunds)))
    return {"refunds_issued": len(refunds), "refunds": refunds}


@router.get("")
async def list_refunds(
    count: int = Query(50, ge=1, le=500),
    session: Session = Depends(require_tenant(READ)),
    store: Store = Depends(get_store),
    refund_agent: RefundAgent = Depends(get_refund_agent),
):
    return await refund_agent.list_refunds(await store.tenants_in(session.tenant_id), count)


@router.get("/{tenant_id}")
async def team_refunds(
    tenant_id: int,
    count: int = Query(50, ge=1, le=500),
    _=Depends(require_team(READ)),
    refund_agent: RefundAgent = Depends(get_refund_agent),
):
    return await refund_agent.list_refunds([tenant_id], count)


@router.post("/{tenant_id}")
async def manual_refund(
    tenant_id: int,
    body: ManualRefund,
    session: Session = Depends(require_team(ADMIN)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
    refund_agent: RefundAgent = Depends(get_refund_agent),
):
    if not await store.get_team(tenant_id):
        raise HTTPException(404, "Team not found")
    refund = await refund_agent.manual_refund(tenant_id, body.tokens, body.reason)
    await users.audit(session.user_id, "refund.manual", tenant_id, str(body.tokens))
    return refund
