from fastapi import APIRouter, Depends, HTTPException

from ..auth import require_team
from ..roles import ADMIN, READ, Session

router = APIRouter(prefix="/api/teams/{tenant_id}/budget", tags=["budgets"])


@router.get("")
async def get_budget(tenant_id: int, _=Depends(require_team(READ))):
    from ..main import store
    team = await store.get_team(tenant_id)
    if not team:
        raise HTTPException(404, "Team not found")
    return {
        "tenant_id": tenant_id,
        "tok_limit": team["tok_limit"],
        "tok_used": team["tok_used"],
        "tok_remaining": max(0, team["tok_limit"] - team["tok_used"]) if team["tok_limit"] else None,
        "inr_limit_micro": team["inr_limit_micro"],
        "inr_used_micro": team["inr_used_micro"],
    }


@router.post("/reset")
async def reset_budget(tenant_id: int, session: Session = Depends(require_team(ADMIN))):
    from ..main import store, users
    team = await store.get_team(tenant_id)
    if not team:
        raise HTTPException(404, "Team not found")
    result = await store.reset_budget(tenant_id)
    await users.audit(session.user_id, "budget.reset", tenant_id)
    return result
