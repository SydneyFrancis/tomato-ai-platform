from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture
def mock_store():
    with patch("app.main.store") as s:
        s.create_team = AsyncMock(return_value={"tenant_id": 1, "name": "demo"})
        s.issue_key = AsyncMock(return_value={"key_id": "key_1", "api_key": "sk-1-abc"})
        yield s


def test_hooks_off_issues_no_key(client, mock_store):
    with patch("app.main.settings.test_hooks", False):
        resp = client.post("/api/eval/team", json={"name": "demo"})
        providers = client.get("/api/eval/providers")
    assert resp.status_code == 404
    assert providers.status_code == 404
    mock_store.issue_key.assert_not_called()


def test_hooks_on_issues_key(client, mock_store):
    with patch("app.main.settings.test_hooks", True):
        resp = client.post("/api/eval/team", json={"name": "demo"})
    assert resp.status_code == 200
    assert resp.json()["key"]["key_id"] == "key_1"
