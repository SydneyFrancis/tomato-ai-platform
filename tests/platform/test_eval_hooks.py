from unittest.mock import AsyncMock, patch

import pytest

from app.deps import get_keys, get_teams
from app.main import app


@pytest.fixture
def mock_store():
    s = AsyncMock()
    s.create_team = AsyncMock(return_value={"tenant_id": 1, "name": "demo"})
    s.issue_key = AsyncMock(return_value={"key_id": "key_1", "api_key": "sk-1-abc"})
    app.dependency_overrides[get_teams] = app.dependency_overrides[get_keys] = lambda: s
    yield s
    app.dependency_overrides.pop(get_teams, None)
    app.dependency_overrides.pop(get_keys, None)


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
    assert resp.json()["api_key"] == "sk-1-abc"


@pytest.mark.parametrize("request_args", [
    {}, {"content": b"", "headers": {"Content-Type": "application/json"}}, {"json": {}},
    {"content": b'{"rpm": 600}', "headers": {"Content-Type": "application/x-www-form-urlencoded"}},
])
def test_the_body_is_optional(client, mock_store, request_args):
    with patch("app.main.settings.test_hooks", True):
        resp = client.post("/api/eval/team", **request_args)
    assert (resp.status_code, resp.json().get("api_key")) == (200, "sk-1-abc")
    mock_store.issue_key.assert_awaited_once_with(1, rpm=600)


@pytest.mark.parametrize("body", [b"not json", b'{"rpm": -1}', b'{"budget_inr": "a lot"}'])
def test_a_wrong_body_is_refused(client, mock_store, body):
    with patch("app.main.settings.test_hooks", True):
        assert client.post("/api/eval/team", content=body).status_code == 422
    mock_store.create_team.assert_not_called()


def test_team_gets_the_limits_and_topics_it_asked_for(client):
    s = AsyncMock()
    s.create_team = AsyncMock(return_value={"tenant_id": 1, "name": "demo", "inr_limit_micro": 2_500_000})
    s.update_team = AsyncMock(return_value={"tenant_id": 1, "name": "demo", "inr_limit_micro": 2_500_000})
    s.issue_key = AsyncMock(return_value={"key_id": "key_1", "api_key": "sk-1-abc", "rpm": 7})
    app.dependency_overrides[get_teams] = app.dependency_overrides[get_keys] = lambda: s
    with patch("app.main.settings.test_hooks", True):
        team = client.post("/api/eval/team", json={"budget_inr": 2.5, "rpm": 7, "blocked_topics": ["casino"]}).json()
    app.dependency_overrides.pop(get_teams, None)
    app.dependency_overrides.pop(get_keys, None)
    assert team["team"]["inr_limit_micro"] == 2_500_000 and team["key"]["rpm"] == 7
    assert s.create_team.call_args.kwargs["inr_limit_micro"] == 2_500_000
    s.set_blocked_topics.assert_awaited_once_with(1, ["casino"])
