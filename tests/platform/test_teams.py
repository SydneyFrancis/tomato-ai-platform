from unittest.mock import AsyncMock


def test_create_team(admin_client, mock_store):
    mock_store.create_team = AsyncMock(return_value={
        "tenant_id": 1, "status": "active", "tok_limit": 1000000,
        "inr_limit_micro": 500000000, "tok_used": 0, "inr_used_micro": 0,
    })
    resp = admin_client.post("/api/teams", json={"name": "alpha"})
    assert resp.status_code == 200
    assert resp.json()["tenant_id"] == 1


def test_list_teams(admin_client, mock_store):
    mock_store.list_teams = AsyncMock(return_value=[{"tenant_id": 1}, {"tenant_id": 2}])
    resp = admin_client.get("/api/teams")
    assert resp.status_code == 200
    assert len(resp.json()) == 2


def test_get_team_not_found(admin_client, mock_store):
    mock_store.get_team = AsyncMock(return_value=None)
    resp = admin_client.get("/api/teams/999")
    assert resp.status_code == 404


def test_update_team(admin_client, mock_store):
    mock_store.update_team = AsyncMock(return_value={
        "tenant_id": 1, "status": "disabled", "tok_limit": 1000000,
    })
    resp = admin_client.put("/api/teams/1", json={"status": "disabled"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "disabled"
