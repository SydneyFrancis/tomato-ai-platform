"""API keys of the teams. Only a hash is stored, and the gateway looks it up in Redis."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from ..config import DEFAULT_RPM
from ..models import ApiKey
from ..redis_keys import PLATFORM
from .base import CachedStore, seconds

KEY_PREFIX = "apikey:"
PLAYGROUND_KEY_ID = "playground"


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def generate_api_key(tenant_id: int) -> str:
    return f"sk-{tenant_id}-{secrets.token_hex(16)}"


def _int_or_none(val: str | int | None) -> int | None:
    if val is None or val == "":
        return None
    return int(val)


def _key_dict(k: ApiKey) -> dict:
    return {
        "key_id": k.key_id, "tenant_id": k.tenant_id, "rpm": k.rpm,
        "status": "revoked" if k.revoked_at else "active",
        "created_by": str(k.created_by) if k.created_by else "",
        "created_at": seconds(k.created_at),
    }


class KeyStore(CachedStore):
    async def issue_key(self, tenant_id: int, rpm: int = DEFAULT_RPM, created_by: str = "") -> dict:
        api_key = generate_api_key(tenant_id)
        row = ApiKey(
            tenant_id=tenant_id, key_id=f"key_{secrets.token_hex(8)}", key_hash=hash_key(api_key),
            rpm=rpm, created_by=_int_or_none(created_by),
        )
        async with self.Session(tenant_id) as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        await self._cache_key(row)
        return {"key_id": row.key_id, "api_key": api_key, "tenant_id": tenant_id, "rpm": rpm}

    async def playground_key(self, tenant_id: int, secret: str) -> str:
        """The key that the portal's playground uses for a team. It is derived, so it need not be stored."""
        digest = hmac.new(secret.encode(), f"{PLAYGROUND_KEY_ID}:{tenant_id}".encode(), hashlib.sha256).hexdigest()
        api_key = f"sk-{tenant_id}-{digest[:32]}"
        added = insert(ApiKey).values(
            tenant_id=tenant_id, key_id=PLAYGROUND_KEY_ID, key_hash=hash_key(api_key), rpm=DEFAULT_RPM,
        )
        async with self.Session(tenant_id) as session:
            row = (await session.execute(added.on_conflict_do_update(
                index_elements=[ApiKey.tenant_id, ApiKey.key_id], set_={"key_hash": added.excluded.key_hash},
            ).returning(ApiKey))).scalar_one()
            await session.commit()
        await self._cache_key(row)
        return api_key

    async def list_keys(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.created_at),
            )
            return [_key_dict(k) for k in result.scalars()]

    async def active_keys_created_by(self, user_id: str) -> list[dict]:
        uid = _int_or_none(user_id)
        if uid is None:
            return []
        async with self.Session(PLATFORM) as session:
            result = await session.execute(
                select(ApiKey).where(ApiKey.created_by == uid, ApiKey.revoked_at.is_(None)),
            )
            return [_key_dict(k) for k in result.scalars()]

    async def revoke_key(self, tenant_id: int, key_id: str) -> bool:
        async with self.Session(tenant_id) as session:
            key_hash = (await session.execute(
                update(ApiKey).where(
                    ApiKey.tenant_id == tenant_id, ApiKey.key_id == key_id, ApiKey.revoked_at.is_(None),
                ).values(revoked_at=func.now()).returning(ApiKey.key_hash),
            )).scalar_one_or_none()
            await session.commit()
        if key_hash is None:
            return False
        await self.r.hset(KEY_PREFIX + key_hash, "status", "revoked")
        return True

    async def _cache_key(self, k: ApiKey) -> None:
        await self.r.hset(KEY_PREFIX + k.key_hash, mapping=_key_dict(k))

    async def sync(self) -> None:
        async with self.Session(PLATFORM) as session:
            keys = (await session.execute(select(ApiKey).where(ApiKey.revoked_at.is_(None)))).scalars().all()
        for k in keys:
            await self._cache_key(k)
