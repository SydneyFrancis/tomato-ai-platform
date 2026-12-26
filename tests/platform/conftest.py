import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "platform"))

import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient

ORIGIN = "http://localhost:3000"

os.environ["TOMATO_JWT_SECRET"] = "unit-test-secret-that-is-long-enough"
os.environ["TOMATO_INTERNAL_TOKEN"] = "secret"
os.environ["TOMATO_DATABASE_URL"] = "postgresql://not-used"
os.environ["TOMATO_PORTAL_ORIGIN"] = ORIGIN
os.environ["TOMATO_COOKIE_SECURE"] = "false"

from app.auth import current_session  # noqa: E402
from app.deps import (  # noqa: E402
    Services, get_evals, get_keys, get_prompts, get_teams, get_users,
)
from app.main import app  # noqa: E402
from app.roles import ACTIVE, Session, User  # noqa: E402
from app.redis_keys import PLATFORM  # noqa: E402

STORES = (get_teams, get_keys, get_prompts, get_evals)


def _fake_connect(fake_redis):
    @asynccontextmanager
    async def _connect(database_url, redis_url):
        engine = MagicMock()
        engine.dispose = AsyncMock()
        sf = MagicMock()
        yield sf, fake_redis
    return _connect


@pytest.fixture
def client():
    """The app on an empty in-memory Redis and a mock SQLAlchemy engine, nobody signed in."""
    fake = FakeAsyncRedis(decode_responses=True)
    with (
        patch("app.main.connect", new=_fake_connect(fake)),
        patch.object(Services, "sync_to_redis", new_callable=AsyncMock),
    ):
        with TestClient(app) as c:
            c.headers["Content-Type"] = "application/json"
            yield c


@pytest.fixture
def admin_client(client):
    """Signed in as an admin without going through login."""
    admin = User(user_id="1", email="admin@x.io", status=ACTIVE, is_admin=True, token_version=1)
    app.dependency_overrides[current_session] = lambda: Session(admin, PLATFORM, expires_at=2**31)
    yield client
    app.dependency_overrides.clear()


@pytest.fixture
def mock_store(client):
    """One mock in place of every store a route asks for."""
    store = AsyncMock()
    users = AsyncMock()
    users.audit = AsyncMock()
    users.get = AsyncMock(return_value=None)
    users.get_many = AsyncMock(return_value={})
    for get in STORES:
        app.dependency_overrides[get] = lambda: store
    app.dependency_overrides[get_users] = lambda: users
    yield store
    for get in (*STORES, get_users):
        app.dependency_overrides.pop(get, None)
