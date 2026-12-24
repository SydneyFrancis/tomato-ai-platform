"""Async Postgres connection for ai-service (read/write via tomato_ai role)."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


def _asyncpg_url(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    return dsn


def create_engine(dsn: str, pool_size: int = 5) -> AsyncEngine:
    return create_async_engine(
        _asyncpg_url(dsn), pool_size=pool_size, pool_pre_ping=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
