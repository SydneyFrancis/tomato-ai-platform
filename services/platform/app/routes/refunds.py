from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from ..auth import require_admin

router = APIRouter(prefix="/api/refunds", tags=["refunds"])


class ManualRefund(BaseModel):
    tokens: int
    reason: str = "manual"


@router.post("/scan")
async def scan_refunds(count: int = Query(200, ge=1, le=1000), _=Depends(require_admin)):
    from ..main import refund_agent
    refunds = await refund_agent.scan_and_refund(count=count)
    return {"refunds_issued": len(refunds), "refunds": refunds}


@router.get("")
async def list_refunds(count: int = Query(50, ge=1, le=500), _=Depends(require_admin)):
    from ..main import refund_agent
    return await refund_agent.list_refunds(count=count)


@router.get("/{team_id}")
async def team_refunds(team_id: str, count: int = Query(50, ge=1, le=500), _=Depends(require_admin)):
    from ..main import refund_agent
    return await refund_agent.refunds_for_team(team_id, count=count)


@router.post("/{team_id}")
async def manual_refund(team_id: str, body: ManualRefund, _=Depends(require_admin)):
    from ..main import refund_agent
    return await refund_agent.manual_refund(team_id, body.tokens, body.reason)
