from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import require_team
from ..config import DEFAULT_RPM
from ..roles import DELETE, READ, WRITE, Session

# Only an admin may go above this, or use 0 for no limit.
MAX_MEMBER_RPM = 600

router = APIRouter(prefix="/api/teams/{tenant_id}/keys", tags=["keys"])


class IssueKey(BaseModel):
    rpm: int = Field(DEFAULT_RPM, ge=0)


@router.post("")
async def issue_key(tenant_id: int, body: IssueKey, session: Session = Depends(require_team(WRITE))):
    from ..main import store, users
    if not session.user.is_admin and not 1 <= body.rpm <= MAX_MEMBER_RPM:
        raise HTTPException(400, f"rpm must be between 1 and {MAX_MEMBER_RPM}")
    if not await store.get_team(tenant_id):
        raise HTTPException(404, "Team not found")
    key = await store.issue_key(tenant_id, body.rpm, created_by=session.user_id)
    await users.audit(session.user_id, "key.create", tenant_id, key["key_id"])
    return key


@router.get("")
async def list_keys(tenant_id: int, _=Depends(require_team(READ))):
    from ..main import store, users
    keys = await store.list_keys(tenant_id)
    creators = {k["created_by"] for k in keys if k.get("created_by")}
    emails = {uid: found.email for uid in creators if (found := await users.get(uid))}
    return [{**k, "created_by": emails.get(k.get("created_by"), "")} for k in keys]


@router.delete("/{key_id}")
async def revoke_key(tenant_id: int, key_id: str, session: Session = Depends(require_team(DELETE))):
    from ..main import store, users
    if not await store.revoke_key(tenant_id, key_id):
        raise HTTPException(404, "Key not found")
    await users.audit(session.user_id, "key.revoke", tenant_id, key_id)
    return {"key_id": key_id, "status": "revoked"}
