import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient

ORIGIN = "http://localhost:3000"

# app.main reads its settings when it is imported.
os.environ["TOMATO_JWT_SECRET"] = "unit-test-secret-that-is-long-enough"
os.environ["TOMATO_PORTAL_ORIGIN"] = ORIGIN
os.environ["TOMATO_COOKIE_SECURE"] = "false"

from app.auth import current_session  # noqa: E402
from app.main import app  # noqa: E402
from app.pg_store import Store  # noqa: E402
from app.roles import ACTIVE, Session, User  # noqa: E402
from app.tables import PLATFORM  # noqa: E402


def _fake_engine():
    engine = MagicMock()
    engine.dispose = AsyncMock()
    return engine


@pytest.fixture
def client():
    """The app on an empty in-memory Redis and a mock SQLAlchemy engine, nobody signed in."""
    fake = FakeAsyncRedis(decode_responses=True)
    with (
        patch("app.main.aioredis.from_url", return_value=fake),
        patch("app.main.create_engine", return_value=_fake_engine()),
        patch("app.main.create_session_factory", return_value=MagicMock()),
        patch.object(Store, "sync_all_to_redis", new_callable=AsyncMock),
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
    with patch("app.main.store") as s, patch("app.main.users") as u:
        u.audit = AsyncMock()
        u.get = AsyncMock(return_value=None)
        yield s
