from fastapi import APIRouter, Depends

from ..auth import require_team
from ..deps import get_teams, get_users, or_404
from ..roles import ADMIN, READ, Session
from ..stores import TeamStore, UserStore

router = APIRouter(prefix="/api/teams/{tenant_id}/budget", tags=["budgets"])


@router.get("")
async def get_budget(tenant_id: int, _=Depends(require_team(READ)), teams: TeamStore = Depends(get_teams)):
    team = or_404(await teams.get_team(tenant_id), "Team not found")
    return {
        "tenant_id": tenant_id,
        "tok_limit": team["tok_limit"],
        "tok_used": team["tok_used"],
        "tok_remaining": max(0, team["tok_limit"] - team["tok_used"]),
        "inr_limit_micro": team["inr_limit_micro"],
        "inr_used_micro": team["inr_used_micro"],
    }


@router.post("/reset")
async def reset_budget(
    tenant_id: int,
    session: Session = Depends(require_team(ADMIN)),
    teams: TeamStore = Depends(get_teams),
    users: UserStore = Depends(get_users),
):
    or_404(await teams.get_team(tenant_id), "Team not found")
    result = await teams.reset_budget(tenant_id)
    await users.audit(session.user_id, "budget.reset", tenant_id)
    return result
