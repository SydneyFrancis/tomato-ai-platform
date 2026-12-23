from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth import clear_session, current_session, start_session
from ..config import Settings
from ..deps import get_settings, get_store, get_users
from ..passwords import MAX_LENGTH, hash_password, problem_with, verify_password
from ..pg_store import Store
from ..pg_user_store import UserStore
from ..roles import ACTIVE, READ, ROLE_PERMISSIONS, Session
from ..tables import PLATFORM

EMAIL_MAX_LENGTH = 254
TOKEN_MAX_LENGTH = 128

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Login(BaseModel):
    email: str = Field(max_length=EMAIL_MAX_LENGTH)
    password: str = Field(max_length=MAX_LENGTH)


class AcceptLink(BaseModel):
    token: str = Field(max_length=TOKEN_MAX_LENGTH)
    password: str


class SwitchTenant(BaseModel):
    tenant_id: int


async def _profile(session: Session, store: Store) -> dict:
    """Who is signed in, the tenant this session is for, and the ones it could switch to."""
    user = session.user
    tenants = [
        {"tenant_id": t["tenant_id"], "name": t["name"]}
        for t in await store.list_teams() if user.can(READ, t["tenant_id"])
    ]
    if user.can(READ, PLATFORM):
        tenants.insert(0, {"tenant_id": PLATFORM, "name": "All teams"})
    return {
        **user.public(),
        "tenant_id": session.tenant_id,
        "tenants": tenants,
        "permissions": {tenant: sorted(ROLE_PERMISSIONS.get(role, ())) for tenant, role in user.roles.items()},
    }


@router.post("/login")
async def login(
    body: Login,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    users: UserStore = Depends(get_users),
    store: Store = Depends(get_store),
):
    address = request.client.host if request.client else "unknown"
    wait = await users.count_attempt(body.email, address)
    if wait:
        raise HTTPException(429, "Too many attempts. Try again later.", headers={"Retry-After": str(wait)})
    user = await users.get_by_email(body.email)
    usable_hash = user.password_hash if user and user.status == ACTIVE else ""
    if not await verify_password(usable_hash, body.password):
        raise HTTPException(401, "Email or password is wrong")
    await users.clear_attempt(body.email, address)
    await users.record_login(user.user_id)
    await users.audit(user.user_id, "login")
    return await _profile(start_session(response, user, user.default_tenant(), settings), store)


@router.post("/accept")
async def accept_link(
    body: AcceptLink,
    response: Response,
    settings: Settings = Depends(get_settings),
    users: UserStore = Depends(get_users),
    store: Store = Depends(get_store),
):
    problem = problem_with(body.password)
    if problem:
        raise HTTPException(400, problem)
    user_id, token_version = await users.use_link(body.token) or ("", 0)
    if not user_id or not await users.set_password(user_id, await hash_password(body.password), token_version):
        raise HTTPException(400, "This link has expired or was already used. Ask an admin for a new one.")
    user = await users.get(user_id)
    await users.audit(user_id, "password.set")
    return await _profile(start_session(response, user, user.default_tenant(), settings), store)


@router.get("/me")
async def me(session: Session = Depends(current_session), store: Store = Depends(get_store)):
    return await _profile(session, store)


@router.post("/switch")
async def switch_tenant(
    body: SwitchTenant,
    response: Response,
    session: Session = Depends(current_session),
    settings: Settings = Depends(get_settings),
    store: Store = Depends(get_store),
):
    """Issue a token for another tenant the user belongs to. The session does not last longer for it."""
    known = body.tenant_id == PLATFORM or await store.get_team(body.tenant_id)
    if not known or not session.user.can(READ, body.tenant_id):
        raise HTTPException(404, "Team not found")
    return await _profile(start_session(response, session.user, body.tenant_id, settings, session.expires_at), store)


@router.post("/logout")
async def logout(
    response: Response,
    session: Session = Depends(current_session),
    settings: Settings = Depends(get_settings),
    users: UserStore = Depends(get_users),
):
    await users.end_sessions(session.user_id)
    clear_session(response, settings)
    return {"status": "signed_out"}
