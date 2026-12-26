"""Single values the server remembers, such as which team is the demo team."""

from __future__ import annotations

from sqlalchemy import select

from ..models import ServerMeta
from ..redis_keys import PLATFORM
from .base import SqlStore


class MetaStore(SqlStore):
    async def get_meta(self, key: str) -> str | None:
        async with self.Session(PLATFORM) as session:
            result = await session.execute(select(ServerMeta.value).where(ServerMeta.key == key))
            return result.scalar_one_or_none()

    async def set_meta(self, key: str, value: str) -> None:
        async with self.Session(PLATFORM) as session:
            await session.merge(ServerMeta(key=key, value=value))
            await session.commit()
