"""Read-only database connections for the MCP service.

Postgres: read-only session (enforced at connection level).
Redis: read-only commands only (XREVRANGE, HGETALL, HGET, GET, XLEN).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from .config import POOL_SIZE


def create_engine(dsn: str) -> AsyncEngine:
    return create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1), pool_size=POOL_SIZE, max_overflow=0, pool_pre_ping=True,
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def connect(database_url: str, redis_url: str) -> AsyncGenerator[tuple[async_sessionmaker[AsyncSession], aioredis.Redis], None]:
    rdb = aioredis.from_url(redis_url, decode_responses=True)
    engine = create_engine(database_url)
    sf = create_session_factory(engine)
    try:
        yield sf, rdb
    finally:
        await engine.dispose()
        await rdb.aclose()
