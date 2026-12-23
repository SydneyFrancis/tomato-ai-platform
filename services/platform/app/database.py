"""SQLAlchemy async engine and session factory for Postgres with RLS.

The 0001_schema.sql migration enables RLS on tenant-scoped tables.
The ALTER ROLE in 0002 sets the default GUC to tenant_id=0 (PLATFORM),
so every connection starts with platform-level access and all rows visible.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

PLATFORM = 0


def _asyncpg_url(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    return dsn


def create_engine(dsn: str, pool_size: int = 10) -> AsyncEngine:
    return create_async_engine(
        _asyncpg_url(dsn), pool_size=pool_size, pool_pre_ping=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
