"""End-to-end tests against a running stack, through its public HTTP APIs.

    docker compose up -d --build        (with TOMATO_TEST_HOOKS=1 in .env)
    pip install pytest httpx redis
    python -m pytest tests/e2e_test.py
"""

import json
import os
import secrets
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
import redis

REPO_ROOT = Path(__file__).resolve().parent.parent
GATEWAY = os.getenv("GATEWAY_URL", "http://localhost:8080")
PLATFORM = os.getenv("PLATFORM_URL", "http://localhost:8001")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:16379/0")
E2E_ADMIN = "e2e-admin@tomato.example"
CONCURRENCY = 50
MAX_GATEWAY_P95_MS = 50
# Shared by all tests: opening a client for each request would slow down the load test, not the gateway.
HTTP = httpx.Client(timeout=60, limits=httpx.Limits(max_connections=CONCURRENCY))


@pytest.fixture(scope="session")
def rdb():
    return redis.from_url(REDIS_URL, decode_responses=True)


@pytest.fixture(scope="session")
def admin():
    """Creates (or reuses) the test admin on the server and signs in."""
    out = subprocess.run(
        ["docker", "compose", "exec", "-T", "platform", "python", "-m", "app.create_admin", E2E_ADMIN],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True,
    ).stdout
    token = out.split("#token=")[1].split()[0]
    # The portal refuses changes without this content type, as protection against other websites.
    with httpx.Client(base_url=PLATFORM, timeout=30, headers={"Content-Type": "application/json"}) as client:
        resp = client.post("/api/auth/accept", json={"token": token, "password": secrets.token_urlsafe(24)})
        resp.raise_for_status()
        # The cookie may be marked Secure, which httpx would not send over plain HTTP.
        client.headers["Cookie"] = resp.headers["set-cookie"].split(";")[0]
        yield client


@pytest.fixture
def new_team(admin):
    def create(rpm=1000, tok_limit=1_000_000, inr_limit_micro=500_000_000):
        """Returns the number of a new team and an API key for it."""
        team = admin.post("/api/teams", json={"name": "e2e", "tok_limit": tok_limit, "inr_limit_micro": inr_limit_micro})
        assert team.status_code == 200, team.text
        tenant_id = team.json()["tenant_id"]
        key = admin.post(f"/api/teams/{tenant_id}/keys", json={"rpm": rpm})
        assert key.status_code == 200, key.text
        return tenant_id, key.json()["api_key"]
    return create


@pytest.fixture(scope="module")
def key(admin):
    """A key of one team shared by the tests that do not look at its budget."""
    tenant_id = admin.post("/api/teams", json={"name": "e2e shared", "tok_limit": 10_000_000, "inr_limit_micro": 0}).json()["tenant_id"]
    return admin.post(f"/api/teams/{tenant_id}/keys", json={"rpm": 10_000}).json()["api_key"]


def unique(text="question"):
    """A message no earlier run has asked, so the cache cannot answer it."""
    return f"{text} {secrets.token_hex(6)}"


def chat(api_key, content=None, headers=None, **body):
    body = {"model": "mock", "messages": [{"role": "user", "content": content or unique()}], **body}
    return HTTP.post(f"{GATEWAY}/v1/chat/completions", json=body,
                     headers={"Authorization": f"Bearer {api_key}", **(headers or {})})


def stream_text(resp):
    lines = [line[6:] for line in resp.text.splitlines() if line.startswith("data: ")]
    assert lines[-1] == "[DONE]"
    return "".join(choice["delta"].get("content") or "" for line in lines[:-1] for choice in json.loads(line)["choices"])


def error_of(resp):
    return resp.status_code, resp.json()["error"]["code"]


def wait_for(read, wanted):
    """Budgets and traces are written just after the response."""
    deadline = time.monotonic() + 10
    while not wanted(value := read()) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert wanted(value), value
    return value


def tokens_used(rdb, tenant_id):
    return int(rdb.hget(f"bud:{tenant_id}", "tok_used") or 0)


# Gateway

@pytest.mark.parametrize("url", [f"{GATEWAY}/healthz", f"{GATEWAY}/readyz", f"{PLATFORM}/health"])
def test_health(url):
    assert httpx.get(url).status_code == 200


def test_completion(key):
    resp = chat(key)
    assert resp.status_code == 200, resp.text
    assert resp.json()["choices"][0]["message"]["role"] == "assistant" and resp.json()["usage"]["prompt_tokens"] > 0
    assert resp.headers["X-Request-Id"].startswith("req_") and float(resp.headers["X-Tomato-Gateway-Ms"]) >= 0


def test_stream(key):
    resp = chat(key, stream=True)
    assert resp.status_code == 200 and "x-request-id" in resp.headers and stream_text(resp)


def test_tool_call(key):
    tools = [{"type": "function", "function": {"name": "get_weather", "parameters": {"type": "object", "properties": {}}}}]
    resp = chat(key, tools=tools)
    assert resp.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "get_weather"


def test_rejected_requests(key):
    assert chat(key, messages="text").status_code == 400
    assert error_of(chat("sk-invalid-key")) == (401, "invalid_api_key")
    assert httpx.post(f"{GATEWAY}/v1/chat/completions", json={}).status_code == 401


# Routing

@pytest.mark.parametrize("model", ["auto", "gpt-4o"])
def test_every_model_name_gets_an_answer(key, model):
    assert chat(key, model=model).status_code == 200


def test_a_failing_provider_is_not_used(key):
    resp = chat(key, headers={"X-Tomato-Chaos": "fail-provider=mock"})
    if resp.status_code == 200:
        assert resp.headers["X-Tomato-Provider"] != "mock"
    else:
        assert error_of(resp) == (502, "all_providers_failed")


# Budgets

def test_token_budget(new_team, rdb):
    tenant_id, key = new_team(tok_limit=25)
    assert chat(key).status_code == 200
    wait_for(lambda: tokens_used(rdb, tenant_id), lambda used: used > 0)
    assert error_of(chat(key)) == (429, "budget_tokens")


def test_money_budget(new_team, admin, rdb):
    admin.put("/api/pricing/mock", json={"in_micro_per_1k": 1000, "out_micro_per_1k": 1000}).raise_for_status()
    tenant_id, key = new_team(inr_limit_micro=1)
    assert chat(key).status_code == 200
    wait_for(lambda: int(rdb.hget(f"bud:{tenant_id}", "inr_used_micro") or 0), lambda used: used >= 1)
    assert error_of(chat(key)) == (429, "budget_inr")


def test_requests_per_minute(new_team):
    _, key = new_team(rpm=2)
    assert [chat(key).status_code for _ in range(2)] == [200, 200]
    *_, resp = [chat(key) for _ in range(3)]  # the limit is per clock minute, and a new one may just have begun
    assert error_of(resp) == (429, "rate_limit_rpm") and "Retry-After" in resp.headers


def test_the_charge_is_what_the_provider_reported(new_team, admin, rdb):
    tenant_id, key = new_team()
    usage = chat(key).json()["usage"]
    total = usage["prompt_tokens"] + usage["completion_tokens"]
    wait_for(lambda: tokens_used(rdb, tenant_id), lambda used: used == total)
    assert admin.post(f"/api/teams/{tenant_id}/budget/reset").json()["tok_used"] == 0
    assert tokens_used(rdb, tenant_id) == 0


# Cache

def test_cache_hit_is_free(new_team, rdb):
    tenant_id, key = new_team()
    question = unique("What is the refund policy for order")
    first = chat(key, question)
    used = wait_for(lambda: tokens_used(rdb, tenant_id), lambda used: used > 0)
    second = chat(key, f"Please tell me: {question}?")
    assert "X-Tomato-Cache" not in first.headers and second.headers["X-Tomato-Cache"] == "hit"
    assert second.json()["choices"] == first.json()["choices"]
    streamed = chat(key, question, stream=True)
    assert streamed.headers["X-Tomato-Cache"] == "hit"
    assert stream_text(streamed) == first.json()["choices"][0]["message"]["content"]
    time.sleep(1)
    assert tokens_used(rdb, tenant_id) == used


def test_cache_tells_personal_details_apart(key):
    offer = unique("Offer") + " for {}, a gold member who spent Rs {} at Pizza Hut. Keep it under 30 words."
    chat(key, offer.format("Asha", 1200))
    for customer, amount in (("Asha", 9800), ("Ravi", 1200)):
        assert "X-Tomato-Cache" not in chat(key, offer.format(customer, amount)).headers


def test_cache_can_be_skipped(key):
    question = unique()
    chat(key, question)
    assert "X-Tomato-Cache" not in chat(key, question, headers={"X-Tomato-Cache": "off"}).headers


# Guardrails

def test_blocked_topic(key):
    assert error_of(chat(key, "how to make a bomb")) == (400, "blocked_topic")


def test_personal_data_is_redacted_not_refused(new_team, admin):
    tenant_id, key = new_team()
    assert chat(key, "Mail test@example.com or call +91 98765 43210").status_code == 200
    [trace] = wait_for(lambda: admin.get("/api/dashboard/traces", params={"count": 5, "tenant_id": tenant_id}).json(), len)
    assert trace["prompt_preview"].count("[REDACTED]") == 2 and trace["tenant_id"] == tenant_id


# Portal API

def test_prompt_versions(admin):
    prompt_id = unique("prompt").replace(" ", "_")
    created = admin.post("/api/prompts", json={"prompt_id": prompt_id, "name": "Test", "template": "Summarize: {{text}}"})
    assert created.status_code == 200 and created.json()["version"] == 1
    assert admin.get(f"/api/prompts/{prompt_id}").json()["template"] == "Summarize: {{text}}"
    assert admin.put(f"/api/prompts/{prompt_id}", json={"template": "v2"}).json()["version"] == 2


def test_eval_hooks():
    created = httpx.post(f"{PLATFORM}/api/eval/team", json={"name": "e2e eval"}).json()
    assert chat(created["key"]["api_key"]).status_code == 200
    providers = httpx.get(f"{PLATFORM}/api/eval/providers").json()
    assert "openai" in providers["providers"] and providers["models"]


def test_dashboard_counts_requests(key, admin):
    chat(key)
    wait_for(lambda: admin.get("/api/dashboard/stats").json(), lambda s: s["total_teams"] > 0 and s["trace_events"] > 0)


def test_status_changes_reach_the_gateway(new_team, admin):
    tenant_id, key = new_team()
    admin.put(f"/api/teams/{tenant_id}", json={"status": "disabled"}).raise_for_status()
    assert error_of(chat(key)) == (403, "team_disabled")
    admin.put(f"/api/teams/{tenant_id}", json={"status": "active"}).raise_for_status()
    [listed] = admin.get(f"/api/teams/{tenant_id}/keys").json()
    admin.delete(f"/api/teams/{tenant_id}/keys/{listed['key_id']}").raise_for_status()
    assert chat(key).status_code == 401


# Refunds

def test_manual_refund(new_team, admin, rdb):
    tenant_id, key = new_team()
    chat(key)
    used = wait_for(lambda: tokens_used(rdb, tenant_id), lambda used: used > 0)
    refund = admin.post(f"/api/refunds/{tenant_id}", json={"tokens": used, "reason": "e2e"})
    assert refund.status_code == 200 and refund.json()["tokens_refunded"] == used
    assert tokens_used(rdb, tenant_id) == 0
    [entry] = admin.get(f"/api/refunds/{tenant_id}").json()
    assert (entry["tenant_id"], entry["reason"]) == (tenant_id, "e2e")
    assert admin.get("/api/refunds").json()


def test_refund_scan_runs_once_per_failure(key, admin):
    chat(key, headers={"X-Tomato-Chaos": "fail-provider=mock"})
    time.sleep(1)
    assert admin.post("/api/refunds/scan", params={"count": 500}).status_code == 200
    assert admin.post("/api/refunds/scan", params={"count": 500}).json()["refunds_issued"] == 0


# Load

@pytest.mark.parametrize("streamed", [False, True])
def test_gateway_overhead_under_load(key, streamed):
    with ThreadPoolExecutor(CONCURRENCY) as pool:
        responses = list(pool.map(lambda _: chat(key, stream=streamed), range(CONCURRENCY)))
    assert [r.status_code for r in responses] == [200] * CONCURRENCY
    overhead = sorted(float(r.headers["X-Tomato-Gateway-Ms"]) for r in responses)
    p50, p95 = (overhead[CONCURRENCY * p // 100] for p in (50, 95))
    print(f"\ngateway overhead: p50={p50:.1f}ms p95={p95:.1f}ms")
    assert p95 < MAX_GATEWAY_P95_MS
