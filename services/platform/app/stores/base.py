"""What every store shares: a database session for one tenant, and Redis where the gateway reads a copy."""

from abc import ABC, abstractmethod
from datetime import datetime

import redis.asyncio as aioredis

from ..database import TenantSessions


def seconds(moment: datetime) -> int:
    return int(moment.timestamp())


class SqlStore:
    """Rows in Postgres. A session only sees the tenant it was opened for, PLATFORM sees all of them."""

    def __init__(self, session_factory: TenantSessions):
        self.Session = session_factory


class CachedStore(SqlStore, ABC):
    """Rows in Postgres, with a copy in Redis that the gateway reads on every request."""

    def __init__(self, session_factory: TenantSessions, redis: aioredis.Redis):
        super().__init__(session_factory)
        self.r = redis

    @abstractmethod
    async def sync(self) -> None:
        """Copy everything to Redis, at startup."""
