from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import require_team
from ..config import DEFAULT_RPM
from ..deps import get_store, get_users, or_404
from ..store import Store
from ..user_store import UserStore
from ..roles import DELETE, READ, WRITE, Session

MAX_MEMBER_RPM = 600

router = APIRouter(prefix="/api/teams/{tenant_id}/keys", tags=["keys"])


class IssueKey(BaseModel):
    rpm: int = Field(DEFAULT_RPM, ge=0)


@router.post("")
async def issue_key(
    tenant_id: int,
    body: IssueKey,
    session: Session = Depends(require_team(WRITE)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    if not session.user.is_admin and not 1 <= body.rpm <= MAX_MEMBER_RPM:
        raise HTTPException(400, f"rpm must be between 1 and {MAX_MEMBER_RPM}")
    or_404(await store.get_team(tenant_id), "Team not found")
    key = await store.issue_key(tenant_id, body.rpm, created_by=session.user_id)
    await users.audit(session.user_id, "key.create", tenant_id, key["key_id"])
    return key


@router.get("")
async def list_keys(
    tenant_id: int,
    _=Depends(require_team(READ)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    keys = await store.list_keys(tenant_id)
    creators = await users.get_many({k["created_by"] for k in keys})
    return [{**k, "created_by": creators[k["created_by"]].email if k["created_by"] in creators else ""} for k in keys]


@router.delete("/{key_id}")
async def revoke_key(
    tenant_id: int,
    key_id: str,
    session: Session = Depends(require_team(DELETE)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    or_404(await store.revoke_key(tenant_id, key_id), "Key not found")
    await users.audit(session.user_id, "key.revoke", tenant_id, key_id)
    return {"key_id": key_id, "status": "revoked"}
