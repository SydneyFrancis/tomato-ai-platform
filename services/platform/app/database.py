"""Connections to Postgres and Redis.

Every database session is opened for one tenant, and row-level security (db/migrations/0001_schema.sql) then hides
the rows of all others. PLATFORM (0) covers every tenant.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from sqlalchemy import event, text
from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

# Together with the pools of ai-service this must stay below max_connections in docker-compose.yml, so there
# is no overflow: a request waits for a free connection instead.
POOL_SIZE = 10
POOL_WAIT_SECONDS = 5
CONNECT_TIMEOUT_SECONDS = 3
QUERY_TIMEOUT_SECONDS = 30
# Classes of SQLSTATE: connection failure, out of resources, shutting down or starting up
UNREACHABLE_SQLSTATES = ("08", "53", "57")
SET_TENANT = text("SELECT set_config('app.tenant_id', :tenant_id, true)")

TenantSessions = Callable[[int], AsyncSession]


def create_engine(dsn: str) -> AsyncEngine:
    return create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1),
        pool_size=POOL_SIZE, max_overflow=0, pool_timeout=POOL_WAIT_SECONDS, pool_pre_ping=True,
        connect_args={"timeout": CONNECT_TIMEOUT_SECONDS, "command_timeout": QUERY_TIMEOUT_SECONDS},
    )


@event.listens_for(Session, "after_begin")
def _set_tenant(session, _transaction, connection) -> None:
    """The setting ends with the transaction, so a pooled connection never carries it to the next user."""
    connection.execute(SET_TENANT, {"tenant_id": str(session.info["tenant_id"])})


def create_session_factory(engine: AsyncEngine) -> TenantSessions:
    make_session = async_sessionmaker(engine, expire_on_commit=False)
    return lambda tenant_id: make_session(info={"tenant_id": tenant_id})


@asynccontextmanager
async def connect(database_url: str, redis_url: str) -> AsyncGenerator[tuple[TenantSessions, aioredis.Redis], None]:
    rdb = aioredis.from_url(redis_url, decode_responses=True)
    engine = create_engine(database_url)
    sf = create_session_factory(engine)
    try:
        yield sf, rdb
    finally:
        await engine.dispose()
        await rdb.aclose()


def is_unreachable(exc: Exception) -> bool:
    """Whether Postgres could not be reached, as opposed to refusing what it was sent."""
    sqlstate = getattr(getattr(exc, "orig", exc), "sqlstate", None) or ""
    return isinstance(exc, (OSError, PoolTimeout, InterfaceError, OperationalError)) or sqlstate[:2] in UNREACHABLE_SQLSTATES
