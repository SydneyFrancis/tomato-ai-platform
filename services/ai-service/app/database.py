"""Async Postgres connection for ai-service (read/write via tomato_ai role)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

# Each of the 4 worker processes has its own pool. Together with platform's 10 they must stay below
# max_connections in docker-compose.yml, so there is no overflow: a request waits for a free one instead.
POOL_SIZE = 5
POOL_WAIT_SECONDS = 5
CONNECT_TIMEOUT_SECONDS = 3
QUERY_TIMEOUT_SECONDS = 10
# For lookups that a client is waiting for, and that a request can do without.
LOOKUP_TIMEOUT_SECONDS = 1
# Classes of SQLSTATE: connection failure, out of resources, shutting down or starting up
UNREACHABLE_SQLSTATES = ("08", "53", "57")
SET_TENANT = text("SELECT set_config('app.tenant_id', :tid, true)")


def create_engine(dsn: str) -> AsyncEngine:
    return create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1),
        pool_size=POOL_SIZE, max_overflow=0, pool_timeout=POOL_WAIT_SECONDS, pool_pre_ping=True,
        connect_args={"timeout": CONNECT_TIMEOUT_SECONDS, "command_timeout": QUERY_TIMEOUT_SECONDS},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def tenant_session(db: async_sessionmaker[AsyncSession], tenant_id: int) -> AsyncIterator[AsyncSession]:
    """A session that row-level security limits to one tenant (0 covers every tenant)."""
    async with db() as session:
        await session.execute(SET_TENANT, {"tid": str(tenant_id)})
        yield session


async def lookup(query: Coroutine[Any, Any, Any]) -> Any:
    """The result of a query, or TimeoutError after LOOKUP_TIMEOUT_SECONDS.

    The query is a task of its own, because a connection that hangs also takes long to cancel.
    """
    task = asyncio.create_task(query)
    done, _ = await asyncio.wait({task}, timeout=LOOKUP_TIMEOUT_SECONDS)
    if not done:
        task.cancel()
        raise TimeoutError("Postgres did not answer in time")
    return task.result()


def is_unreachable(exc: Exception) -> bool:
    """Whether Postgres could not be reached, as opposed to refusing what it was sent."""
    sqlstate = getattr(getattr(exc, "orig", exc), "sqlstate", None) or ""
    return isinstance(exc, (OSError, PoolTimeout, InterfaceError, OperationalError)) or sqlstate[:2] in UNREACHABLE_SQLSTATES
