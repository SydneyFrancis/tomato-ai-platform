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


def test_create_team(client, mock_store):
    mock_store.get_team = AsyncMock(return_value=None)
    mock_store.create_team = AsyncMock(return_value={
        "team_id": "alpha", "status": "active", "tok_limit": 1000000,
        "inr_limit_micro": 500000000, "tok_used": 0, "inr_used_micro": 0,
    })
    resp = client.post("/api/teams", json={"team_id": "alpha"})
    assert resp.status_code == 200
    assert resp.json()["team_id"] == "alpha"


def test_create_team_duplicate(client, mock_store):
    mock_store.get_team = AsyncMock(return_value={"team_id": "alpha"})
    resp = client.post("/api/teams", json={"team_id": "alpha"})
    assert resp.status_code == 400


def test_list_teams(client, mock_store):
    mock_store.list_teams = AsyncMock(return_value=[{"team_id": "a"}, {"team_id": "b"}])
    resp = client.get("/api/teams")
    assert resp.status_code == 200
    assert len(resp.json()) == 2


def test_get_team_not_found(client, mock_store):
    mock_store.get_team = AsyncMock(return_value=None)
    resp = client.get("/api/teams/missing")
    assert resp.status_code == 404


def test_update_team(client, mock_store):
    mock_store.update_team = AsyncMock(return_value={
        "team_id": "alpha", "status": "disabled", "tok_limit": 1000000,
    })
    resp = client.put("/api/teams/alpha", json={"status": "disabled"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "disabled"
