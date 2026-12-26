from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import check_team, current_session, require_platform_admin, require_team
from ..config import DEFAULT_INR_LIMIT, DEFAULT_TOK_LIMIT, MICRO_INR
from ..deps import get_store, get_users, or_404
from ..store import Store
from ..user_store import UserStore
from ..roles import ADMIN, DELETE, READ, WRITE, Session

NAME_MAX_LENGTH = 64
VALID_POLICIES = {
    "routing_policy": {"default", "cheapest", "fastest", "quality"},
    "budget_policy": {"soft", "hard"},
}

router = APIRouter(prefix="/api/teams", tags=["teams"])


class CreateTeam(BaseModel):
    name: str = Field("", max_length=NAME_MAX_LENGTH)
    tok_limit: int = Field(DEFAULT_TOK_LIMIT, ge=0)
    inr_limit_micro: int = Field(DEFAULT_INR_LIMIT * MICRO_INR, ge=0)
    routing_policy: str = "default"
    budget_policy: str = "soft"


class UpdateTeam(BaseModel):
    status: Literal["active", "disabled"] | None = None
    tok_limit: int | None = Field(None, ge=0)
    inr_limit_micro: int | None = Field(None, ge=0)
    routing_policy: str | None = None
    budget_policy: str | None = None


def _check_policies(fields: dict) -> None:
    for name in VALID_POLICIES.keys() & fields.keys():
        if fields[name] not in VALID_POLICIES[name]:
            raise HTTPException(400, f"Invalid {name}, must be one of: {VALID_POLICIES[name]}")


@router.post("")
async def create_team(
    body: CreateTeam,
    session: Session = Depends(require_platform_admin),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    fields = body.model_dump()
    _check_policies(fields)
    team = await store.create_team(**fields)
    await users.audit(session.user_id, "team.create", team["tenant_id"])
    return team


@router.get("")
async def list_teams(session: Session = Depends(current_session), store: Store = Depends(get_store)):
    return [t for t in await store.list_teams() if session.can(READ, t["tenant_id"])]


@router.get("/{tenant_id}")
async def get_team(tenant_id: int, _=Depends(require_team(READ)), store: Store = Depends(get_store)):
    return or_404(await store.get_team(tenant_id), "Team not found")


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
    if VALID_POLICIES.keys() & fields.keys():
        check_team(session, WRITE, tenant_id)
        _check_policies(fields)
    if "status" in fields:
        check_team(session, DELETE, tenant_id)
    if "tok_limit" in fields or "inr_limit_micro" in fields:
        check_team(session, ADMIN, tenant_id)
    result = or_404(await store.update_team(tenant_id, **fields), "Team not found")
    if fields:
        await users.audit(session.user_id, "team.update", tenant_id, ",".join(f"{k}={v}" for k, v in fields.items()))
    return result
