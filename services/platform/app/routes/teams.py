from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_admin

router = APIRouter(prefix="/api/teams", tags=["teams"])


VALID_ROUTING_POLICIES = {"default", "cheapest", "fastest", "quality"}


class CreateTeam(BaseModel):
    team_id: str
    tok_limit: int = 1_000_000
    inr_limit_micro: int = 500_000_000
    routing_policy: str = "default"


class UpdateTeam(BaseModel):
    status: str | None = None
    tok_limit: int | None = None
    inr_limit_micro: int | None = None
    routing_policy: str | None = None


@router.post("")
async def create_team(body: CreateTeam, _=Depends(require_admin)):
    from ..main import store
    existing = await store.get_team(body.team_id)
    if existing:
        raise HTTPException(400, f"Team {body.team_id} already exists")
    if body.routing_policy not in VALID_ROUTING_POLICIES:
        raise HTTPException(400, f"Invalid routing_policy, must be one of: {VALID_ROUTING_POLICIES}")
    return await store.create_team(body.team_id, body.tok_limit, body.inr_limit_micro, body.routing_policy)


@router.get("")
async def list_teams(_=Depends(require_admin)):
    from ..main import store
    return await store.list_teams()


@router.get("/{team_id}")
async def get_team(team_id: str, _=Depends(require_admin)):
    from ..main import store
    team = await store.get_team(team_id)
    if not team:
        raise HTTPException(404, "Team not found")
    return team


@router.put("/{team_id}")
async def update_team(team_id: str, body: UpdateTeam, _=Depends(require_admin)):
    from ..main import store
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if "routing_policy" in fields and fields["routing_policy"] not in VALID_ROUTING_POLICIES:
        raise HTTPException(400, f"Invalid routing_policy, must be one of: {VALID_ROUTING_POLICIES}")
    result = await store.update_team(team_id, **fields)
    if not result:
        raise HTTPException(404, "Team not found")
    return result
