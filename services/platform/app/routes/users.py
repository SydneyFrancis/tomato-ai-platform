from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth import require_platform_admin, require_tenant
from ..config import Settings
from ..deps import get_settings, get_store, get_users
from ..pg_store import Store
from ..pg_user_store import UserStore
from ..roles import MANAGE, ROLE_PERMISSIONS, Session, User
from ..tables import PLATFORM
from .auth import EMAIL_MAX_LENGTH

EMAIL_PATTERN = r"^\s*[^@\s]+@[^@\s]+\.[^@\s]+\s*$"

router = APIRouter(prefix="/api", tags=["users"])


class InviteUser(BaseModel):
    email: str = Field(max_length=EMAIL_MAX_LENGTH, pattern=EMAIL_PATTERN)
    is_admin: bool = False
    roles: dict[int, str] = {}


class UpdateUser(BaseModel):
    is_admin: bool | None = None
    status: Literal["active", "disabled"] | None = None
    roles: dict[int, str] | None = None


async def _check_roles(roles: dict[int, str], store: Store) -> None:
    for tenant_id, role in roles.items():
        if role not in ROLE_PERMISSIONS:
            raise HTTPException(400, f"Role must be one of: {', '.join(ROLE_PERMISSIONS)}")
        if tenant_id != PLATFORM and not await store.get_team(tenant_id):
            raise HTTPException(400, f"Tenant {tenant_id} does not exist")


async def _changeable(user_id: str, users: UserStore) -> User:
    """Nobody can disable, demote or make a password link for root here, not even an admin."""
    user = await users.get(user_id)
    if not user:
        raise HTTPException(404, "User not found")
    if user.is_root:
        raise HTTPException(403, "The root account can only be managed on the server")
    return user


async def _link_for(user_id: str, users: UserStore, settings: Settings) -> str:
    token = await users.new_link(user_id)
    if not token:
        raise HTTPException(409, "Enable this user first")
    return link_url(token, settings)


def link_url(token: str, settings: Settings | None = None) -> str:
    if settings is None:
        settings = Settings()
    return f"{settings.portal_origin}/accept#token={token}"


@router.get("/users")
async def list_users(_=Depends(require_platform_admin), users: UserStore = Depends(get_users)):
    return [u.public() for u in await users.list_users()]


@router.post("/users")
async def invite_user(
    body: InviteUser,
    admin: Session = Depends(require_platform_admin),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
    settings: Settings = Depends(get_settings),
):
    await _check_roles(body.roles, store)
    user = await users.create(body.email, body.is_admin, created_by=admin.user_id)
    if not user:
        raise HTTPException(409, "A user with this email already exists")
    await users.replace_roles(user.user_id, body.roles)
    link = await _link_for(user.user_id, users, settings)
    await users.audit(admin.user_id, "user.invite", target=user.user_id)
    return {"user": (await users.get(user.user_id)).public(), "link": link}


@router.put("/users/{user_id}")
async def update_user(
    user_id: str,
    body: UpdateUser,
    admin: Session = Depends(require_platform_admin),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    await _changeable(user_id, users)
    if body.roles is not None:
        await _check_roles(body.roles, store)
    await users.set_access(user_id, body.is_admin, body.status)
    if body.roles is not None:
        await users.replace_roles(user_id, body.roles)
    changes = ",".join(sorted(body.model_dump(exclude_none=True)))
    await users.audit(admin.user_id, "user.update", target=f"{user_id} {changes}")
    return (await users.get(user_id)).public()


@router.post("/users/{user_id}/link")
async def new_link(
    user_id: str,
    admin: Session = Depends(require_platform_admin),
    users: UserStore = Depends(get_users),
    settings: Settings = Depends(get_settings),
):
    await _changeable(user_id, users)
    link = await _link_for(user_id, users, settings)
    await users.audit(admin.user_id, "user.link", target=user_id)
    return {"link": link}


@router.get("/users/{user_id}/keys")
async def keys_created_by(user_id: str, _=Depends(require_platform_admin), store: Store = Depends(get_store)):
    """Active API keys this user created: they keep working after the user is disabled."""
    return await store.active_keys_created_by(user_id)


@router.get("/audit")
async def audit_log(
    count: int = Query(100, ge=1, le=1000),
    session: Session = Depends(require_tenant(MANAGE)),
    store: Store = Depends(get_store),
    users: UserStore = Depends(get_users),
):
    """This session's tenant, or everything for the platform."""
    events = await users.read_audit(await store.tenants_in(session.tenant_id), count)
    emails = {uid: u.email for uid in {e["user_id"] for e in events} if (u := await users.get(uid))}
    return [{**e, "email": emails.get(e["user_id"], "")} for e in events]
