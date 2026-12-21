from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_admin

router = APIRouter(prefix="/api/teams/{team_id}/keys", tags=["keys"])


class IssueKey(BaseModel):
    rpm: int = 60


@router.post("")
async def issue_key(team_id: str, body: IssueKey, _=Depends(require_admin)):
    from ..main import store
    team = await store.get_team(team_id)
    if not team:
        raise HTTPException(404, "Team not found")
    return await store.issue_key(team_id, body.rpm)


@router.get("")
async def list_keys(team_id: str, _=Depends(require_admin)):
    from ..main import store
    return await store.list_keys(team_id)


@router.delete("/{key_id}")
async def revoke_key(team_id: str, key_id: str, _=Depends(require_admin)):
    from ..main import store
    ok = await store.revoke_key(key_id)
    if not ok:
        raise HTTPException(404, "Key not found")
    return {"key_id": key_id, "status": "revoked"}
