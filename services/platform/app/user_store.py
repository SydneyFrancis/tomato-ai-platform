"""Portal users, tenant membership, one-time links, login throttling and the audit log.

Users are not tenant-owned, because one person can belong to several tenants.
What ties them to a tenant is tenant_members:{tenant_id}, user id -> role.
"""

from __future__ import annotations

import hashlib
import secrets
import time

import redis.asyncio as aioredis

from .roles import DISABLED, INVITED, User
from .tables import PLATFORM, TENANTS, table

USER_PREFIX = "user:"
USER_EMAIL_PREFIX = "user_email:"
USER_LINK_PREFIX = "user_link:"
USERS_INDEX = "users"
# User id of the server owner. Written once, only by app.create_admin --root.
ROOT_USER = "root_user"
LOGIN_FAIL_PREFIX = "login_fail:"
LOGIN_FAIL_IP_PREFIX = "login_fail_ip:"

LINK_TTL_SECONDS = 72 * 3600
LOGIN_WINDOW_SECONDS = 15 * 60
MAX_FAILURES_PER_EMAIL = 5
MAX_FAILURES_PER_IP = 50
AUDIT_MAX_EVENTS = 10_000  # per tenant

# Each script is one atomic step, so parallel requests cannot interleave.

# KEYS user_email, user, users. ARGV user_id, then hash fields. 0 if the email is taken.
CREATE_USER = """
if redis.call('SET', KEYS[1], ARGV[1], 'NX') == false then return 0 end
redis.call('HSET', KEYS[2], unpack(ARGV, 2))
redis.call('SADD', KEYS[3], ARGV[1])
return 1
"""

# KEYS root_user, user. ARGV user_id, link hash, ttl, link prefix. Makes this user root if nobody is, and opens
# the link that sets the root password. One step, so nobody who knows the account can slip in between.
CLAIM_ROOT = """
local root = redis.call('GET', KEYS[1])
if root and root ~= ARGV[1] then return 0 end
local old_link = redis.call('HGET', KEYS[2], 'link_hash')
if old_link then redis.call('DEL', ARGV[4] .. old_link) end
if not root then
  redis.call('SET', KEYS[1], ARGV[1])
  redis.call('HDEL', KEYS[2], 'password_hash')
  redis.call('HSET', KEYS[2], 'status', 'invited', 'is_admin', '1')
  redis.call('HINCRBY', KEYS[2], 'token_version', 1)
end
redis.call('HSET', KEYS[2], 'link_hash', ARGV[2])
redis.call('SET', ARGV[4] .. ARGV[2], ARGV[1], 'EX', ARGV[3])
return 1
"""

# KEYS user, root_user. ARGV link hash, user_id, ttl, link prefix. Replaces any earlier link. Never for root.
NEW_LINK = """
if redis.call('GET', KEYS[2]) == ARGV[2] then return 0 end
local current = redis.call('HMGET', KEYS[1], 'status', 'link_hash')
if not current[1] or current[1] == 'disabled' then return 0 end
if current[2] then redis.call('DEL', ARGV[4] .. current[2]) end
redis.call('HSET', KEYS[1], 'link_hash', ARGV[1])
redis.call('SET', ARGV[4] .. ARGV[1], ARGV[2], 'EX', ARGV[3])
return 1
"""

# KEYS user_link. ARGV link hash, user prefix. Returns the user id and token_version once.
USE_LINK = """
local user_id = redis.call('GET', KEYS[1])
if not user_id then return false end
redis.call('DEL', KEYS[1])
local user = ARGV[2] .. user_id
local current = redis.call('HMGET', user, 'status', 'link_hash', 'token_version')
if current[1] == 'disabled' or current[2] ~= ARGV[1] then return false end
redis.call('HDEL', user, 'link_hash')
return {user_id, current[3]}
"""

# KEYS user. ARGV password hash, token_version seen when the link was used. Ends existing sessions. Refused if the
# account changed in between, for example because it became root.
SET_PASSWORD = """
local current = redis.call('HMGET', KEYS[1], 'status', 'token_version')
if not current[1] or current[1] == 'disabled' or current[2] ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], 'password_hash', ARGV[1], 'status', 'active')
redis.call('HINCRBY', KEYS[1], 'token_version', 1)
return 1
"""

# KEYS user, root_user. ARGV user_id, is_admin or '', status or '', link prefix. Disabling ends sessions and the open link.
SET_ACCESS = """
if redis.call('GET', KEYS[2]) == ARGV[1] then return 0 end
local current = redis.call('HMGET', KEYS[1], 'is_admin', 'status', 'password_hash', 'link_hash')
if not current[2] then return 0 end
local status = current[2]
if ARGV[3] == 'disabled' then
  status = 'disabled'
elseif ARGV[3] == 'active' and status == 'disabled' then
  status = (current[3] and current[3] ~= '') and 'active' or 'invited'
end
redis.call('HSET', KEYS[1], 'is_admin', ARGV[2] ~= '' and ARGV[2] or current[1], 'status', status)
if status == 'disabled' and current[2] ~= 'disabled' then
  redis.call('HINCRBY', KEYS[1], 'token_version', 1)
  if current[4] then
    redis.call('DEL', ARGV[4] .. current[4])
    redis.call('HDEL', KEYS[1], 'link_hash')
  end
end
return 1
"""

# KEYS per-email counter, per-address counter. A success does not count as a failure.
CLEAR_ATTEMPT = """
redis.call('DEL', KEYS[1])
if redis.call('EXISTS', KEYS[2]) == 1 then redis.call('DECR', KEYS[2]) end
return 1
"""


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class UserStore:
    def __init__(self, redis: aioredis.Redis):
        self.r = redis

    async def get(self, user_id: str) -> User | None:
        tenant_ids = [PLATFORM, *map(int, await self.r.hkeys(TENANTS))]
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.hgetall(USER_PREFIX + user_id)
            pipe.get(ROOT_USER)
            for tenant_id in tenant_ids:
                pipe.hget(table("tenant_members", tenant_id), user_id)
            data, root_id, *roles = await pipe.execute()
        if not data:
            return None
        is_root = user_id == root_id
        return User(
            user_id=user_id,
            email=data.get("email", ""),
            status=data.get("status", DISABLED),
            is_root=is_root,
            is_admin=is_root or data.get("is_admin") == "1",
            token_version=int(data.get("token_version", 0)),
            created_at=int(data.get("created_at", 0)),
            last_login_at=int(data.get("last_login_at", 0)),
            roles={tenant_id: role for tenant_id, role in zip(tenant_ids, roles) if role},
            password_hash=data.get("password_hash", ""),
        )

    async def root_id(self) -> str | None:
        return await self.r.get(ROOT_USER)

    async def claim_root(self, user_id: str) -> str | None:
        """Make this user root and return a one-time token, or None if someone else is root.

        The first claim also drops the password and every session, because someone else may have them.
        """
        token = secrets.token_urlsafe(32)
        claimed = await self.r.eval(
            CLAIM_ROOT, 2, ROOT_USER, USER_PREFIX + user_id, user_id, _sha256(token), LINK_TTL_SECONDS, USER_LINK_PREFIX,
        )
        return token if claimed else None

    async def get_by_email(self, email: str) -> User | None:
        user_id = await self.r.get(USER_EMAIL_PREFIX + normalize_email(email))
        return await self.get(user_id) if user_id else None

    async def list_users(self) -> list[User]:
        users = [await self.get(user_id) for user_id in await self.r.smembers(USERS_INDEX)]
        return sorted((u for u in users if u), key=lambda u: u.email)

    async def create(self, email: str, is_admin: bool = False, created_by: str = "") -> User | None:
        """Create an invited user, or return None when the email is taken."""
        user_id = f"usr_{secrets.token_hex(8)}"
        email = normalize_email(email)
        created = await self.r.eval(
            CREATE_USER, 3, USER_EMAIL_PREFIX + email, USER_PREFIX + user_id, USERS_INDEX, user_id,
            "email", email, "status", INVITED, "is_admin", "1" if is_admin else "0",
            "token_version", "1", "created_at", str(int(time.time())), "created_by", created_by,
        )
        return await self.get(user_id) if created else None

    async def new_link(self, user_id: str) -> str | None:
        """Return a one-time token, or None if the user is missing, disabled or root."""
        token = secrets.token_urlsafe(32)
        made = await self.r.eval(
            NEW_LINK, 2, USER_PREFIX + user_id, ROOT_USER, _sha256(token), user_id, LINK_TTL_SECONDS, USER_LINK_PREFIX,
        )
        return token if made else None

    async def use_link(self, token: str) -> tuple[str, int] | None:
        """Return the user id and token_version, once."""
        link_hash = _sha256(token)
        used = await self.r.eval(USE_LINK, 1, USER_LINK_PREFIX + link_hash, link_hash, USER_PREFIX)
        return (used[0], int(used[1])) if used else None

    async def set_password(self, user_id: str, password_hash: str, token_version: int) -> bool:
        """Return False if the account was disabled or changed since token_version was read."""
        return bool(await self.r.eval(
            SET_PASSWORD, 1, USER_PREFIX + user_id, password_hash, token_version,
        ))

    async def set_access(self, user_id: str, is_admin: bool | None = None, status: str | None = None) -> bool:
        """Return False if there is no such user, or it is root."""
        admin_arg = "" if is_admin is None else str(int(is_admin))
        return bool(await self.r.eval(
            SET_ACCESS, 2, USER_PREFIX + user_id, ROOT_USER, user_id, admin_arg, status or "", USER_LINK_PREFIX,
        ))

    async def members(self, tenant_id: int) -> dict[str, str]:
        """User id -> role."""
        return await self.r.hgetall(table("tenant_members", tenant_id))

    async def set_role(self, user_id: str, tenant_id: int, role: str) -> None:
        await self.r.hset(table("tenant_members", tenant_id), user_id, role)

    async def remove_role(self, user_id: str, tenant_id: int) -> bool:
        return bool(await self.r.hdel(table("tenant_members", tenant_id), user_id))

    async def replace_roles(self, user_id: str, roles: dict[int, str]) -> None:
        tenant_ids = [PLATFORM, *map(int, await self.r.hkeys(TENANTS))]
        async with self.r.pipeline(transaction=True) as pipe:
            for tenant_id in tenant_ids:
                if tenant_id in roles:
                    pipe.hset(table("tenant_members", tenant_id), user_id, roles[tenant_id])
                else:
                    pipe.hdel(table("tenant_members", tenant_id), user_id)
            await pipe.execute()

    async def record_login(self, user_id: str) -> None:
        await self.r.hset(USER_PREFIX + user_id, "last_login_at", str(int(time.time())))

    async def end_sessions(self, user_id: str) -> None:
        await self.r.hincrby(USER_PREFIX + user_id, "token_version", 1)

    async def count_attempt(self, email: str, address: str) -> int:
        """Count a login before the password is checked. Returns seconds to wait, 0 to go on."""
        by_email, by_address = self._attempt_keys(email, address)
        async with self.r.pipeline(transaction=True) as pipe:
            for key in (by_email, by_address):
                pipe.incr(key)
                pipe.expire(key, LOGIN_WINDOW_SECONDS, nx=True)
                pipe.ttl(key)
            tries, _, wait, ip_tries, _, ip_wait = await pipe.execute()
        if ip_tries > MAX_FAILURES_PER_IP:
            return max(ip_wait, 1)
        if tries > MAX_FAILURES_PER_EMAIL:
            return max(wait, 1)
        return 0

    async def clear_attempt(self, email: str, address: str) -> None:
        await self.r.eval(CLEAR_ATTEMPT, 2, *self._attempt_keys(email, address))

    @staticmethod
    def _attempt_keys(email: str, address: str) -> tuple[str, str]:
        return f"{LOGIN_FAIL_PREFIX}{normalize_email(email)}:{address}", LOGIN_FAIL_IP_PREFIX + address

    async def audit(self, user_id: str, action: str, tenant_id: int = PLATFORM, target: str = "") -> None:
        """Record who did what, in the log of the tenant it concerns. Never pass secrets as target."""
        await self.r.xadd(table("audit.events", tenant_id), {
            "ts": str(int(time.time())), "user_id": user_id, "action": action,
            "tenant_id": str(tenant_id), "target": target,
        }, maxlen=AUDIT_MAX_EVENTS)

    async def read_audit(self, tenant_ids: list[int], count: int) -> list[dict]:
        """Newest first, across the given tenants."""
        async with self.r.pipeline(transaction=False) as pipe:
            for tenant_id in tenant_ids:
                pipe.xrevrange(table("audit.events", tenant_id), count=count)
            logs = await pipe.execute()
        events = [{"id": entry_id, **fields, "tenant_id": int(fields["tenant_id"])} for log in logs for entry_id, fields in log]
        return sorted(events, key=lambda e: tuple(map(int, e["id"].split("-"))), reverse=True)[:count]
