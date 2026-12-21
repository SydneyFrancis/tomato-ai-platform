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


def test_get_budget(client, mock_store):
    mock_store.get_team = AsyncMock(return_value={
        "team_id": "alpha", "tok_limit": 1000000, "tok_used": 500000,
        "inr_limit_micro": 500000000, "inr_used_micro": 100000000,
    })
    resp = client.get("/api/teams/alpha/budget")
    assert resp.status_code == 200
    data = resp.json()
    assert data["tok_remaining"] == 500000


def test_get_budget_no_limit(client, mock_store):
    mock_store.get_team = AsyncMock(return_value={
        "team_id": "alpha", "tok_limit": 0, "tok_used": 500000,
        "inr_limit_micro": 0, "inr_used_micro": 0,
    })
    resp = client.get("/api/teams/alpha/budget")
    assert resp.status_code == 200
    assert resp.json()["tok_remaining"] is None


def test_reset_budget(client, mock_store):
    mock_store.get_team = AsyncMock(return_value={"team_id": "alpha"})
    mock_store.reset_budget = AsyncMock(return_value={
        "team_id": "alpha", "tok_used": 0, "inr_used_micro": 0,
    })
    resp = client.post("/api/teams/alpha/budget/reset")
    assert resp.status_code == 200
    assert resp.json()["tok_used"] == 0


def test_reset_budget_not_found(client, mock_store):
    mock_store.get_team = AsyncMock(return_value=None)
    resp = client.post("/api/teams/missing/budget/reset")
    assert resp.status_code == 404
