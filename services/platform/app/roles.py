"""Who may do what. A team is a tenant: every role is granted per tenant."""

from __future__ import annotations

from dataclasses import dataclass, field

from .redis_keys import PLATFORM

READ = "read"
WRITE = "write"
DELETE = "delete"
MANAGE = "manage"
# In no role, so only admins and root have it.
ADMIN = "admin"

# A role on PLATFORM applies to every tenant.
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({READ}),
    "member": frozenset({READ, WRITE}),
    "owner": frozenset({READ, WRITE, DELETE, MANAGE}),
}

INVITED = "invited"
ACTIVE = "active"
DISABLED = "disabled"


@dataclass(frozen=True)
class User:
    user_id: str
    email: str
    status: str
    is_admin: bool
    token_version: int
    # The server owner. Always an admin, and nobody can change that through the portal.
    is_root: bool = False
    created_at: int = 0
    last_login_at: int = 0
    # tenant_id -> role
    roles: dict[int, str] = field(default_factory=dict)
    password_hash: str = field(default="", repr=False)

    def can(self, permission: str, tenant_id: int) -> bool:
        if self.is_admin:
            return True
        return any(
            permission in ROLE_PERMISSIONS.get(self.roles.get(scope, ""), frozenset())
            for scope in (tenant_id, PLATFORM)
        )

    def default_tenant(self) -> int | None:
        """Where a new session starts. None when the user has no role yet."""
        return PLATFORM if self.can(READ, PLATFORM) else min(self.roles, default=None)

    def public(self) -> dict:
        return {
            "user_id": self.user_id,
            "email": self.email,
            "status": self.status,
            "is_root": self.is_root,
            "is_admin": self.is_admin,
            "roles": self.roles,
            "created_at": self.created_at,
            "last_login_at": self.last_login_at,
        }


@dataclass(frozen=True)
class Session:
    """A signed-in user working in one tenant. PLATFORM covers all tenants."""

    user: User
    tenant_id: int | None
    expires_at: int

    @property
    def user_id(self) -> str:
        return self.user.user_id

    def can(self, permission: str, tenant_id: int | None = None) -> bool:
        target = self.tenant_id if tenant_id is None else tenant_id
        if target is None or self.tenant_id not in (PLATFORM, target):
            return False
        return self.user.can(permission, target)
