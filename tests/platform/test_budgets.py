from unittest.mock import AsyncMock


def test_get_budget(admin_client, mock_store):
    mock_store.get_team = AsyncMock(return_value={
        "tenant_id": 1, "tok_limit": 1000000, "tok_used": 500000,
        "inr_limit_micro": 500000000, "inr_used_micro": 100000000,
    })
    resp = admin_client.get("/api/teams/1/budget")
    assert resp.status_code == 200
    data = resp.json()
    assert data["tok_remaining"] == 500000


def test_a_limit_of_zero_leaves_nothing(admin_client, mock_store):
    mock_store.get_team = AsyncMock(return_value={
        "tenant_id": 1, "tok_limit": 0, "tok_used": 500000,
        "inr_limit_micro": 0, "inr_used_micro": 0,
    })
    resp = admin_client.get("/api/teams/1/budget")
    assert resp.status_code == 200
    assert resp.json()["tok_remaining"] == 0


def test_reset_budget(admin_client, mock_store):
    mock_store.get_team = AsyncMock(return_value={"tenant_id": 1})
    mock_store.reset_budget = AsyncMock(return_value={
        "tenant_id": 1, "tok_used": 0, "inr_used_micro": 0,
    })
    resp = admin_client.post("/api/teams/1/budget/reset")
    assert resp.status_code == 200
    assert resp.json()["tok_used"] == 0


def test_reset_budget_not_found(admin_client, mock_store):
    mock_store.get_team = AsyncMock(return_value=None)
    resp = admin_client.post("/api/teams/999/budget/reset")
    assert resp.status_code == 404
