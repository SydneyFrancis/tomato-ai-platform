import pytest
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    with patch("app.main.settings") as mock_settings:
        mock_settings.admin_token = ""
        mock_settings.redis_url = "redis://localhost:6379/0"
        from app.main import app
        yield TestClient(app)


@pytest.fixture
def mock_store():
    with patch("app.main.store") as s:
        yield s


def test_issue_key(client, mock_store):
    mock_store.get_team = AsyncMock(return_value={"team_id": "alpha"})
    mock_store.issue_key = AsyncMock(return_value={
        "key_id": "key_abc", "api_key": "sk-alpha-deadbeef", "team_id": "alpha", "rpm": 60,
    })
    resp = client.post("/api/teams/alpha/keys", json={"rpm": 60})
    assert resp.status_code == 200
    assert resp.json()["api_key"].startswith("sk-alpha-")


def test_issue_key_team_not_found(client, mock_store):
    mock_store.get_team = AsyncMock(return_value=None)
    resp = client.post("/api/teams/missing/keys", json={})
    assert resp.status_code == 404


def test_list_keys(client, mock_store):
    mock_store.list_keys = AsyncMock(return_value=[
        {"key_id": "k1", "team_id": "alpha", "rpm": 60, "status": "active"},
    ])
    resp = client.get("/api/teams/alpha/keys")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_revoke_key(client, mock_store):
    mock_store.revoke_key = AsyncMock(return_value=True)
    resp = client.delete("/api/teams/alpha/keys/k1")
    assert resp.status_code == 200
    assert resp.json()["status"] == "revoked"


def test_revoke_key_not_found(client, mock_store):
    mock_store.revoke_key = AsyncMock(return_value=False)
    resp = client.delete("/api/teams/alpha/keys/missing")
    assert resp.status_code == 404
