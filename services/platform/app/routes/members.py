from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import require_team
from ..deps import get_store, get_users
from ..pg_store import Store
from ..pg_user_store import UserStore
from ..roles import DISABLED, MANAGE, READ, ROLE_PERMISSIONS, Session
from .auth import EMAIL_MAX_LENGTH

router = APIRouter(prefix="/api/teams/{tenant_id}/members", tags=["members"])


class SetMember(BaseModel):
    email: str = Field(max_length=EMAIL_MAX_LENGTH)
    role: str


@router.get("")
async def list_members(tenant_id: int, _=Depends(require_team(READ)), users: UserStore = Depends(get_users)):
    roles = await users.members(tenant_id)
    found = [u for user_id in roles if (u := await users.get(user_id))]
    return [
        {"user_id": u.user_id, "email": u.email, "status": u.status, "role": roles[u.user_id]}
        for u in sorted(found, key=lambda u: u.email)
    ]


@router.put("")
async def set_member(
    tenant_id: int,
    body: SetMember,
    session: Session = Depends(require_team(MANAGE)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    """Give an existing user a role on this team.

    Owners cannot create accounts: whoever creates one holds its password link,
    and that person may later get access to other teams.
    """
    if body.role not in ROLE_PERMISSIONS:
        raise HTTPException(400, f"Role must be one of: {', '.join(ROLE_PERMISSIONS)}")
    if not await store.get_team(tenant_id):
        raise HTTPException(404, "Team not found")
    member = await users.get_by_email(body.email)
    if not member or member.status == DISABLED:
        raise HTTPException(404, "No active account with this email. Ask an admin to invite them.")
    await users.set_role(member.user_id, tenant_id, body.role)
    await users.audit(session.user_id, "member.set", tenant_id, f"{member.user_id} {body.role}")
    return {"user_id": member.user_id, "email": member.email, "status": member.status, "role": body.role}


@router.delete("/{user_id}")
async def remove_member(
    tenant_id: int,
    user_id: str,
    session: Session = Depends(require_team(MANAGE)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    if not await store.get_team(tenant_id) or not await users.remove_role(user_id, tenant_id):
        raise HTTPException(404, "Member not found")
    await users.audit(session.user_id, "member.remove", tenant_id, user_id)
    return {"user_id": user_id, "status": "removed"}
