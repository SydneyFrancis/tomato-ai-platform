"""Portal sessions (JWT in a cookie) and the access checks used by the routes."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable

import jwt
from fastapi import Depends, HTTPException, Path, Request, Response
from fastapi.responses import JSONResponse

from .config import Settings
from .roles import ACTIVE, READ, ROLE_PERMISSIONS, Session, User
from .redis_keys import PLATFORM, is_tenant_id

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "tomato-platform"
JWT_AUDIENCE = "tomato-portal"
SESSION_SECONDS = 8 * 3600
COOKIE_NAME = "tomato_session"
# Browsers accept a __Host- cookie only over HTTPS, for this exact host.
SECURE_COOKIE_NAME = "__Host-tomato_session"
REQUIRED_CLAIMS = ("exp", "iat", "sub", "ver", "jti")
# The tenant the page is showing. Not trusted: it only catches a page left open after a switch in another tab.
SHOWN_TENANT_HEADER = "X-Tenant-Id"
# The test hooks have no login, so another site gains nothing by calling them.
HOOKS_PATH = "/api/eval/"
CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def cookie_name(settings: Settings) -> str:
    return SECURE_COOKIE_NAME if settings.cookie_secure else COOKIE_NAME


def start_session(
    response: Response, user: User, tenant_id: int | None, settings: Settings, expires_at: int | None = None,
) -> Session:
    """Sign a token for one tenant. tenant_id is inside the signature, so it cannot be edited."""
    now = int(time.time())
    expires_at = expires_at or now + SESSION_SECONDS
    token = jwt.encode({
        "iss": JWT_ISSUER, "aud": JWT_AUDIENCE, "sub": user.user_id, "tenant_id": tenant_id,
        "ver": user.token_version, "jti": secrets.token_hex(8), "iat": now, "exp": expires_at,
    }, settings.jwt_secret, algorithm=JWT_ALGORITHM)
    response.set_cookie(
        cookie_name(settings), token, max_age=expires_at - now, path="/",
        httponly=True, secure=settings.cookie_secure, samesite="strict",
    )
    return Session(user, tenant_id, expires_at)


def clear_session(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        cookie_name(settings), path="/", httponly=True, secure=settings.cookie_secure, samesite="strict",
    )


def _read_token(token: str, settings: Settings) -> dict | None:
    try:
        claims = jwt.decode(
            token, settings.jwt_secret, algorithms=[JWT_ALGORITHM], audience=JWT_AUDIENCE, issuer=JWT_ISSUER,
            options={"require": list(REQUIRED_CLAIMS)},
        )
    except jwt.InvalidTokenError:
        return None
    # None: signed in, but not in any team yet.
    tenant_id = claims.get("tenant_id")
    return claims if tenant_id is None or is_tenant_id(tenant_id) else None


async def current_session(request: Request) -> Session:
    """The signed-in user and tenant, with access read fresh from Postgres on every request."""
    svc = request.app.state.services
    settings, users = svc.settings, svc.users

    claims = _read_token(request.cookies.get(cookie_name(settings), ""), settings)
    user = await users.get(claims["sub"]) if claims else None
    if not user or user.status != ACTIVE or user.token_version != claims["ver"]:
        raise HTTPException(401, "Sign in to continue")
    session = Session(user, claims.get("tenant_id"), claims["exp"])
    if session.tenant_id is not None and not session.can(READ):
        raise HTTPException(401, "You no longer have access to this team. Sign in again.")
    shown = request.headers.get(SHOWN_TENANT_HEADER)
    if shown is not None and shown != str(session.tenant_id) and not request.url.path.startswith("/api/auth/"):
        raise HTTPException(412, "You switched team in another tab. Nothing was saved.")
    return session


def check_team(session: Session, permission: str, tenant_id: int) -> None:
    """404 hides teams outside this session's tenant; 403 means visible but not allowed."""
    if not session.can(READ, tenant_id):
        raise HTTPException(404, "Team not found")
    if not session.can(permission, tenant_id):
        raise HTTPException(403, f"You need {permission} access to this team")


def check_role(role: str) -> None:
    if role not in ROLE_PERMISSIONS:
        raise HTTPException(400, f"Role must be one of: {', '.join(ROLE_PERMISSIONS)}")


def require_team(permission: str) -> Callable:
    """Permission on the route's {tenant_id}, which must be the session's tenant."""
    async def dependency(tenant_id: int = Path(gt=PLATFORM), session: Session = Depends(current_session)) -> Session:
        check_team(session, permission, tenant_id)
        return session
    dependency.access = f"team:{permission}"
    return dependency


def require_tenant(permission: str) -> Callable:
    """Permission on the session's own tenant. The route must use session.tenant_id for its data."""
    async def dependency(session: Session = Depends(current_session)) -> Session:
        if not session.can(permission):
            raise HTTPException(403, f"You need {permission} access to this team")
        return session
    dependency.access = f"tenant:{permission}"
    return dependency


async def require_platform_admin(session: Session = Depends(current_session)) -> Session:
    if not session.user.is_admin:
        raise HTTPException(403, "Only an admin can do this")
    if session.tenant_id != PLATFORM:
        raise HTTPException(403, "Switch to All teams to do this")
    return session


def require_test_hooks(request: Request) -> None:
    """Hide a route unless TOMATO_TEST_HOOKS is on. These routes have no login."""
    if not request.app.state.services.settings.test_hooks:
        raise HTTPException(status_code=404, detail="Not Found")


current_session.access = "signed_in"
require_platform_admin.access = "platform:admin"
require_test_hooks.access = "test_hooks"


async def block_cross_site_changes(request: Request, call_next: Callable) -> Response:
    """Refuse changes sent by another site: SameSite cookies do not cover login itself."""
    settings = request.app.state.services.settings

    path = request.url.path
    if request.method in CHANGING_METHODS and path.startswith("/api/") and not path.startswith(HOOKS_PATH):
        origin = request.headers.get("Origin")
        # A portal on plain HTTP is also served over HTTPS, and browsers switch to that by themselves.
        portals = (settings.portal_origin, settings.portal_origin.replace("http://", "https://", 1))
        if origin is not None and origin not in portals:
            return JSONResponse({"detail": f"Open the portal at {settings.portal_origin}"}, status_code=403)
        content_type = request.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return JSONResponse({"detail": "Content-Type must be application/json"}, status_code=415)
    return await call_next(request)
