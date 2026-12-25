from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import check_team, current_session, require_platform_admin, require_team
from ..deps import get_store, get_users
from ..store import Store
from ..user_store import UserStore
from ..roles import ADMIN, DELETE, READ, WRITE, Session

NAME_MAX_LENGTH = 64
VALID_ROUTING_POLICIES = {"default", "cheapest", "fastest", "quality"}
VALID_BUDGET_POLICIES = {"soft", "hard"}

router = APIRouter(prefix="/api/teams", tags=["teams"])


class CreateTeam(BaseModel):
    name: str = Field("", max_length=NAME_MAX_LENGTH)
    tok_limit: int = Field(1_000_000, ge=0)
    inr_limit_micro: int = Field(500_000_000, ge=0)
    routing_policy: str = "default"
    budget_policy: str = "soft"


class UpdateTeam(BaseModel):
    status: Literal["active", "disabled"] | None = None
    tok_limit: int | None = Field(None, ge=0)
    inr_limit_micro: int | None = Field(None, ge=0)
    routing_policy: str | None = None
    budget_policy: str | None = None


def _check_policy(policy: str) -> None:
    if policy not in VALID_ROUTING_POLICIES:
        raise HTTPException(400, f"Invalid routing_policy, must be one of: {VALID_ROUTING_POLICIES}")


def _check_budget_policy(policy: str) -> None:
    if policy not in VALID_BUDGET_POLICIES:
        raise HTTPException(400, f"Invalid budget_policy, must be one of: {VALID_BUDGET_POLICIES}")


@router.post("")
async def create_team(
    body: CreateTeam,
    session: Session = Depends(require_platform_admin),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    _check_policy(body.routing_policy)
    _check_budget_policy(body.budget_policy)
    team = await store.create_team(body.name, body.tok_limit, body.inr_limit_micro, body.routing_policy, body.budget_policy)
    await users.audit(session.user_id, "team.create", team["tenant_id"])
    return team


@router.get("")
async def list_teams(session: Session = Depends(current_session), store: Store = Depends(get_store)):
    return [t for t in await store.list_teams() if session.can(READ, t["tenant_id"])]


@router.get("/{tenant_id}")
async def get_team(tenant_id: int, _=Depends(require_team(READ)), store: Store = Depends(get_store)):
    team = await store.get_team(tenant_id)
    if not team:
        raise HTTPException(404, "Team not found")
    return team


@router.put("/{tenant_id}")
async def update_team(
    tenant_id: int,
    body: UpdateTeam,
    session: Session = Depends(require_team(READ)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    """Each field needs its own access: a member must not raise their own budget."""
    fields = body.model_dump(exclude_none=True)
    if "routing_policy" in fields:
        check_team(session, WRITE, tenant_id)
        _check_policy(fields["routing_policy"])
    if "budget_policy" in fields:
        check_team(session, WRITE, tenant_id)
        _check_budget_policy(fields["budget_policy"])
    if "status" in fields:
        check_team(session, DELETE, tenant_id)
    if "tok_limit" in fields or "inr_limit_micro" in fields:
        check_team(session, ADMIN, tenant_id)
    result = await store.update_team(tenant_id, **fields)
    if not result:
        raise HTTPException(404, "Team not found")
    if fields:
        await users.audit(session.user_id, "team.update", tenant_id, ",".join(f"{k}={v}" for k, v in fields.items()))
    return result
