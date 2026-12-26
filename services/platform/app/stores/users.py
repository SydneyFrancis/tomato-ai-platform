"""UserStore: SQLAlchemy async ORM for portal users, membership,
one-time links, and audit.

Redis is used for login-attempt throttling (TTL-based counters).
"""

from __future__ import annotations

import hashlib
import secrets
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

import redis.asyncio as aioredis
from sqlalchemy import ColumnElement, delete, func, select, true, update

from ..database import TenantSessions
from ..models import AuditEvent, TenantMember, UserAccount, UserLink
from ..roles import ACTIVE, DISABLED, INVITED, User
from ..redis_keys import PLATFORM
from .base import SqlStore

LOGIN_FAIL_PREFIX = "login_fail:"
LOGIN_FAIL_IP_PREFIX = "login_fail_ip:"

LINK_TTL_SECONDS = 72 * 3600
LOGIN_WINDOW_SECONDS = 15 * 60
MAX_FAILURES_PER_EMAIL = 5
MAX_FAILURES_PER_IP = 50


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _new_link(user_id: int) -> tuple[str, UserLink]:
    """A one-time token, and the row that stores only its hash."""
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=LINK_TTL_SECONDS)
    return token, UserLink(user_id=user_id, token_hash=_sha256(token), expires_at=expires)


class UserStore(SqlStore):
    def __init__(self, session_factory: TenantSessions, redis: aioredis.Redis):
        super().__init__(session_factory)
        self.r = redis  # counts failed logins

    async def _find(self, condition: ColumnElement[bool]) -> list[User]:
        """Users with their roles, by email."""
        async with self.Session(PLATFORM) as session:
            rows = (await session.execute(
                select(UserAccount).where(condition).order_by(UserAccount.email),
            )).scalars().all()
            members = (await session.execute(
                select(TenantMember).where(TenantMember.user_id.in_([r.user_id for r in rows])),
            )).scalars().all()
        roles: dict[int, dict[int, str]] = defaultdict(dict)
        for m in members:
            roles[m.user_id][m.tenant_id] = m.role
        return [User(
            user_id=str(row.user_id),
            email=row.email,
            status=row.status,
            is_root=row.is_root,
            is_admin=row.is_root or row.is_admin,
            token_version=row.token_version,
            created_at=int(row.created_at.timestamp()),
            last_login_at=int(row.last_login_at.timestamp()) if row.last_login_at else 0,
            roles=roles[row.user_id],
            password_hash=row.password_hash or "",
        ) for row in rows]

    async def get(self, user_id: str) -> User | None:
        return (await self.get_many([user_id])).get(user_id)

    async def get_many(self, user_ids: Iterable[str]) -> dict[str, User]:
        """The ones that exist, by user id and in order of email."""
        ids = [int(uid) for uid in user_ids if uid.isdigit()]
        return {u.user_id: u for u in await self._find(UserAccount.user_id.in_(ids))} if ids else {}

    async def get_by_email(self, email: str) -> User | None:
        return next(iter(await self._find(UserAccount.email == normalize_email(email))), None)

    async def list_users(self) -> list[User]:
        return await self._find(true())

    async def root_id(self) -> str | None:
        async with self.Session(PLATFORM) as session:
            result = await session.execute(
                select(UserAccount.user_id).where(UserAccount.is_root.is_(True)),
            )
            uid = result.scalar_one_or_none()
        return str(uid) if uid is not None else None

    async def claim_root(self, user_id: str) -> str | None:
        uid = int(user_id)
        token, link = _new_link(uid)
        async with self.Session(PLATFORM) as session:
            async with session.begin():
                existing_root = (await session.execute(
                    select(UserAccount.user_id).where(UserAccount.is_root.is_(True)),
                )).scalar_one_or_none()
                if existing_root is not None and existing_root != uid:
                    return None
                if existing_root is None:
                    await session.execute(
                        update(UserAccount).where(UserAccount.user_id == uid).values(
                            is_root=True, is_admin=True, status=INVITED,
                            password_hash=None,
                            token_version=UserAccount.token_version + 1,
                        ),
                    )
                await session.execute(delete(UserLink).where(UserLink.user_id == uid))
                session.add(link)
        return token

    async def create(self, email: str, is_admin: bool = False, created_by: str = "") -> User | None:
        email = normalize_email(email)
        cb = int(created_by) if created_by and created_by.isdigit() else None
        async with self.Session(PLATFORM) as session:
            try:
                user = UserAccount(email=email, status=INVITED, is_admin=is_admin, created_by=cb)
                session.add(user)
                await session.commit()
                await session.refresh(user)
                uid = str(user.user_id)
            except Exception:
                return None
        return await self.get(uid)

    async def new_link(self, user_id: str) -> str | None:
        uid = int(user_id)
        async with self.Session(PLATFORM) as session:
            row = (await session.execute(
                select(UserAccount.is_root, UserAccount.status).where(UserAccount.user_id == uid),
            )).one_or_none()
        if not row or row.is_root or row.status == DISABLED:
            return None
        token, link = _new_link(uid)
        async with self.Session(PLATFORM) as session:
            async with session.begin():
                await session.execute(delete(UserLink).where(UserLink.user_id == uid))
                session.add(link)
        return token

    async def use_link(self, token: str) -> tuple[str, int] | None:
        token_hash = _sha256(token)
        async with self.Session(PLATFORM) as session:
            async with session.begin():
                result = await session.execute(
                    select(UserLink.user_id, UserAccount.status, UserAccount.token_version)
                    .join(UserAccount, UserLink.user_id == UserAccount.user_id)
                    .where(UserLink.token_hash == token_hash, UserLink.expires_at > datetime.now(timezone.utc)),
                )
                row = result.one_or_none()
                if not row or row.status == DISABLED:
                    return None
                await session.execute(delete(UserLink).where(UserLink.token_hash == token_hash))
        return (str(row.user_id), row.token_version)

    async def set_password(self, user_id: str, password_hash: str, token_version: int) -> bool:
        uid = int(user_id)
        async with self.Session(PLATFORM) as session:
            result = await session.execute(
                update(UserAccount).where(
                    UserAccount.user_id == uid,
                    UserAccount.status != DISABLED,
                    UserAccount.token_version == token_version,
                ).values(
                    password_hash=password_hash, status=ACTIVE,
                    token_version=UserAccount.token_version + 1,
                ),
            )
            await session.commit()
        return result.rowcount == 1

    async def set_access(self, user_id: str, is_admin: bool | None = None, status: str | None = None) -> bool:
        uid = int(user_id)
        async with self.Session(PLATFORM) as session:
            row = (await session.execute(
                select(UserAccount.is_root, UserAccount.status, UserAccount.password_hash)
                .where(UserAccount.user_id == uid),
            )).one_or_none()
        if not row or row.is_root:
            return False

        new_status = row.status
        if status == DISABLED:
            new_status = DISABLED
        elif status == ACTIVE and new_status == DISABLED:
            new_status = ACTIVE if row.password_hash else INVITED

        values: dict = {}
        if is_admin is not None:
            values["is_admin"] = is_admin
        if new_status != row.status:
            values["status"] = new_status
            if new_status == DISABLED:
                values["token_version"] = UserAccount.token_version + 1

        if not values:
            return True
        async with self.Session(PLATFORM) as session:
            await session.execute(
                update(UserAccount).where(UserAccount.user_id == uid).values(**values),
            )
            if new_status == DISABLED and row.status != DISABLED:
                await session.execute(delete(UserLink).where(UserLink.user_id == uid))
            await session.commit()
        return True

    # ── Membership ────────────────────────────────────────────────────

    async def members(self, tenant_id: int) -> dict[str, str]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(TenantMember).where(TenantMember.tenant_id == tenant_id),
            )
            rows = result.scalars().all()
        return {str(r.user_id): r.role for r in rows}

    async def set_role(self, user_id: str, tenant_id: int, role: str) -> None:
        uid = int(user_id)
        async with self.Session(tenant_id) as session:
            existing = await session.get(TenantMember, (tenant_id, uid))
            if existing:
                existing.role = role
            else:
                session.add(TenantMember(tenant_id=tenant_id, user_id=uid, role=role))
            await session.commit()

    async def remove_role(self, user_id: str, tenant_id: int) -> bool:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                delete(TenantMember).where(
                    TenantMember.tenant_id == tenant_id, TenantMember.user_id == int(user_id),
                ),
            )
            await session.commit()
        return result.rowcount == 1

    async def replace_roles(self, user_id: str, roles: dict[int, str]) -> None:
        uid = int(user_id)
        async with self.Session(PLATFORM) as session:
            async with session.begin():
                await session.execute(delete(TenantMember).where(TenantMember.user_id == uid))
                for tenant_id, role in roles.items():
                    session.add(TenantMember(tenant_id=tenant_id, user_id=uid, role=role))

    # ── Session lifecycle ─────────────────────────────────────────────

    async def record_login(self, user_id: str) -> None:
        async with self.Session(PLATFORM) as session:
            await session.execute(
                update(UserAccount).where(UserAccount.user_id == int(user_id))
                .values(last_login_at=func.now()),
            )
            await session.commit()

    async def end_sessions(self, user_id: str) -> None:
        async with self.Session(PLATFORM) as session:
            await session.execute(
                update(UserAccount).where(UserAccount.user_id == int(user_id))
                .values(token_version=UserAccount.token_version + 1),
            )
            await session.commit()

    # ── Login throttling (stays in Redis for TTL) ─────────────────────

    async def count_attempt(self, email: str, address: str) -> int:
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
        by_email, by_address = self._attempt_keys(email, address)
        await self.r.delete(by_email)
        if await self.r.exists(by_address):
            await self.r.decr(by_address)

    @staticmethod
    def _attempt_keys(email: str, address: str) -> tuple[str, str]:
        return f"{LOGIN_FAIL_PREFIX}{normalize_email(email)}:{address}", LOGIN_FAIL_IP_PREFIX + address

    # ── Audit ─────────────────────────────────────────────────────────

    async def audit(self, user_id: str, action: str, tenant_id: int = PLATFORM, target: str = "") -> None:
        uid = int(user_id) if user_id and str(user_id).isdigit() else None
        async with self.Session(tenant_id) as session:
            session.add(AuditEvent(tenant_id=tenant_id, user_id=uid, action=action, target=target))
            await session.commit()

    async def read_audit(self, tenant_ids: list[int], count: int) -> list[dict]:
        if not tenant_ids:
            return []
        async with self.Session(PLATFORM) as session:
            result = await session.execute(
                select(AuditEvent)
                .where(AuditEvent.tenant_id.in_(tenant_ids))
                .order_by(AuditEvent.created_at.desc())
                .limit(count),
            )
            rows = result.scalars().all()
        return [{
            "id": str(r.event_id),
            "user_id": str(r.user_id) if r.user_id else "",
            "action": r.action, "target": r.target,
            "tenant_id": r.tenant_id,
            "ts": str(int(r.created_at.timestamp())),
        } for r in rows]
