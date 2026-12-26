from unittest.mock import AsyncMock


def test_issue_key(admin_client, mock_store):
    mock_store.get_team = AsyncMock(return_value={"tenant_id": 1})
    mock_store.issue_key = AsyncMock(return_value={
        "key_id": "key_abc", "api_key": "sk-1-deadbeef", "tenant_id": 1, "rpm": 60,
    })
    resp = admin_client.post("/api/teams/1/keys", json={"rpm": 60})
    assert resp.status_code == 200
    assert resp.json()["api_key"].startswith("sk-1-")


def test_issue_key_team_not_found(admin_client, mock_store):
    mock_store.get_team = AsyncMock(return_value=None)
    resp = admin_client.post("/api/teams/999/keys", json={})
    assert resp.status_code == 404


def test_list_keys(admin_client, mock_store):
    mock_store.list_keys = AsyncMock(return_value=[
        {"key_id": "k1", "tenant_id": 1, "rpm": 60, "status": "active", "created_by": ""},
    ])
    resp = admin_client.get("/api/teams/1/keys")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_revoke_key(admin_client, mock_store):
    mock_store.revoke_key = AsyncMock(return_value=True)
    resp = admin_client.delete("/api/teams/1/keys/k1")
    assert resp.status_code == 200
    assert resp.json()["status"] == "revoked"


def test_revoke_key_not_found(admin_client, mock_store):
    mock_store.revoke_key = AsyncMock(return_value=False)
    resp = admin_client.delete("/api/teams/1/keys/missing")
    assert resp.status_code == 404
