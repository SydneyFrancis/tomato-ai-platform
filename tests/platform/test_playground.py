import json
from functools import partial
from unittest.mock import patch

import httpx


def _post(client, reply):
    seen = []

    def ai_service(request):
        seen.append(request)
        return reply

    with patch("app.routes.playground.httpx.AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(ai_service))):
        resp = client.post("/api/playground/completions", json={"messages": [{"role": "user", "content": "hi"}]})
    return resp, seen[0]


def test_playground_runs_as_the_sessions_tenant(admin_client):
    with patch("app.main.settings.internal_token", "secret"):
        resp, sent = _post(admin_client, httpx.Response(200, json={"choices": []}))
    assert resp.json() == {"choices": []}
    assert (sent.headers["X-Tomato-Tenant"], sent.headers["X-Tomato-Internal-Token"]) == ("0", "secret")
    assert json.loads(sent.content)["model"] == "auto"


def test_playground_passes_errors_on(admin_client):
    for reply in (httpx.Response(429, json={"error": {"message": "slow down"}}), httpx.Response(429, text="slow down")):
        resp, _ = _post(admin_client, reply)
        assert (resp.status_code, resp.json()["detail"]) == (429, "slow down")
