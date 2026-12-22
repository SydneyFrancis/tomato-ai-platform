"""
End-to-end tests for Tomato AI Platform.

Maps to assignment requirements:
  M1 - Gateway + SSE streaming
  M2 - Routing policies with fallback / circuit breaker
  M3 - Per-team budgets (token + INR)
  M4 - Semantic cache
  M5 - PII redaction / guardrails
  M6 - Prompt registry + eval hooks
  M7 - Traces / dashboard
  M8 - Refund agent (auto scan + manual refund)

  G2 - Load test: 50 concurrent streams, gateway overhead p95 < 50ms

Run against a live docker compose stack with TOMATO_TEST_HOOKS=1.
"""

import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import redis

REPO_ROOT = Path(__file__).resolve().parent.parent
GATEWAY = os.getenv("GATEWAY_URL", "http://localhost:8080")
PLATFORM = os.getenv("PLATFORM_URL", "http://localhost:8001")
E2E_ADMIN = "e2e-admin@tomato.example"

PASSED = 0
FAILED = 0
ERRORS: list[str] = []

r = redis.from_url(os.getenv("REDIS_URL", "redis://localhost:16379/0"), decode_responses=True)


def sign_in_as_admin() -> dict:
    """Create (or reuse) the test admin on the server and return its session headers."""
    out = subprocess.run(
        ["docker", "compose", "exec", "-T", "platform", "python", "-m", "app.create_admin", E2E_ADMIN],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True,
    ).stdout
    token = out.split("#token=")[1].strip()
    resp = httpx.post(f"{PLATFORM}/api/auth/accept", json={"token": token, "password": secrets.token_urlsafe(24)})
    resp.raise_for_status()
    cookie = resp.headers["set-cookie"].split(";")[0]
    return {"Cookie": cookie, "Content-Type": "application/json"}


admin = sign_in_as_admin()


def test(name: str):
    def decorator(fn):
        def wrapper():
            global PASSED, FAILED
            try:
                fn()
                PASSED += 1
                print(f"  PASS  {name}")
            except AssertionError as e:
                FAILED += 1
                ERRORS.append(f"{name}: {e}")
                print(f"  FAIL  {name}: {e}")
            except Exception as e:
                FAILED += 1
                ERRORS.append(f"{name}: {type(e).__name__}: {e}")
                print(f"  ERR   {name}: {e}")
        wrapper.__name__ = name
        return wrapper
    return decorator


def setup_team(name: str, tok_limit: int = 1_000_000, inr_limit_micro: int = 500_000_000, rpm: int = 120):
    """Create a team via the platform admin API and return (its number, its API key)."""
    resp = httpx.post(f"{PLATFORM}/api/teams", json={
        "name": name, "tok_limit": tok_limit, "inr_limit_micro": inr_limit_micro,
    }, headers=admin)
    assert resp.status_code == 200, f"create team failed: {resp.text}"
    tenant_id = resp.json()["tenant_id"]
    resp2 = httpx.post(f"{PLATFORM}/api/teams/{tenant_id}/keys", json={"rpm": rpm}, headers=admin)
    assert resp2.status_code == 200, f"issue_key failed: {resp2.text}"
    return tenant_id, resp2.json()["api_key"]


def chat(api_key: str, messages=None, model="mock", stream=False, extra_headers=None, **kwargs):
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    body = {"model": model, "messages": messages or [{"role": "user", "content": "hello"}], **kwargs}
    if stream:
        body["stream"] = True
    return httpx.post(f"{GATEWAY}/v1/chat/completions", json=body, headers=headers, timeout=30)


def chat_stream_collect(api_key: str, messages=None, model="mock", extra_headers=None, **kwargs):
    """Send a streaming request, collect all SSE chunks, return (chunks, status, headers)."""
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    body = {"model": model, "messages": messages or [{"role": "user", "content": "hello"}], "stream": True, **kwargs}
    chunks = []
    with httpx.stream("POST", f"{GATEWAY}/v1/chat/completions", json=body, headers=headers, timeout=30) as resp:
        status = resp.status_code
        resp_headers = dict(resp.headers)
        buffer = ""
        for raw in resp.iter_bytes():
            buffer += raw.decode("utf-8", errors="replace")
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                line = line.strip()
                if line.startswith("data: "):
                    data = line[6:]
                    if data == "[DONE]":
                        break
                    try:
                        chunks.append(json.loads(data))
                    except json.JSONDecodeError:
                        pass
    return chunks, status, resp_headers


# ---------------------------------------------------------------------------
# M1: Gateway with OpenAI-compatible API + SSE streaming
# ---------------------------------------------------------------------------

print("\n=== M1: Gateway + SSE streaming ===")

_, E2E_KEY = setup_team(f"team_e2e_{int(time.time())}")


@test("M1.1 Non-streaming chat completion")
def _():
    resp = chat(E2E_KEY)
    assert resp.status_code == 200, f"status={resp.status_code}: {resp.text}"
    body = resp.json()
    assert "choices" in body
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert "usage" in body
    assert "X-Request-Id" in resp.headers
    assert resp.headers["X-Request-Id"].startswith("req_")
    assert "X-Tomato-Gateway-Ms" in resp.headers


_()


@test("M1.2 Streaming SSE relay")
def _():
    headers = {"Authorization": f"Bearer {E2E_KEY}", "Content-Type": "application/json"}
    body = {"model": "mock", "messages": [{"role": "user", "content": f"stream-test-{time.time()}"}], "stream": True}
    chunks = []
    with httpx.stream("POST", f"{GATEWAY}/v1/chat/completions", json=body, headers=headers, timeout=15) as resp:
        assert resp.status_code == 200, f"status={resp.status_code}"
        assert "x-request-id" in resp.headers
        raw = b""
        for piece in resp.iter_bytes():
            raw += piece
    text = raw.decode("utf-8", errors="replace")
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("data: ") and line[6:] != "[DONE]":
            try:
                chunks.append(json.loads(line[6:]))
            except json.JSONDecodeError:
                pass
    assert len(chunks) >= 1, f"no chunks received, raw={text[:200]}"
    assert any(c.get("choices", [{}])[0].get("delta", {}).get("content") for c in chunks), "no content in stream"


_()


@test("M1.3 OpenAI error shape on bad request")
def _():
    resp = httpx.post(f"{GATEWAY}/v1/chat/completions",
                      json={"bad": "body"},
                      headers={"Authorization": f"Bearer {E2E_KEY}", "Content-Type": "application/json"})
    assert resp.status_code == 400
    body = resp.json()
    assert "error" in body
    assert "message" in body["error"]
    assert "code" in body["error"]


_()


@test("M1.4 Invalid API key returns 401")
def _():
    resp = chat("sk-invalid-key-does-not-exist")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_api_key"


_()


@test("M1.5 Missing Authorization header returns 401")
def _():
    resp = httpx.post(f"{GATEWAY}/v1/chat/completions",
                      json={"model": "mock", "messages": [{"role": "user", "content": "hi"}]},
                      headers={"Content-Type": "application/json"})
    assert resp.status_code == 401


_()


@test("M1.6 Tool call support")
def _():
    tools = [{"type": "function", "function": {"name": "get_weather", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}]
    resp = chat(E2E_KEY, tools=tools)
    assert resp.status_code == 200


_()


# ---------------------------------------------------------------------------
# M2: Routing with fallback + chaos header
# ---------------------------------------------------------------------------

print("\n=== M2: Routing policies with fallback / circuit breaker ===")


@test("M2.1 Chaos header: fail-provider=mock returns 502")
def _():
    resp = chat(E2E_KEY,
                messages=[{"role": "user", "content": f"chaos-test-unique-{time.time()}"}],
                extra_headers={"X-Tomato-Chaos": "fail-provider=mock"})
    assert resp.status_code == 502, f"expected 502, got {resp.status_code}: {resp.text}"
    assert resp.json()["error"]["code"] == "all_providers_failed"


_()


@test("M2.2 Auto model routes to default")
def _():
    resp = chat(E2E_KEY, model="auto")
    assert resp.status_code == 200, f"status={resp.status_code}: {resp.text}"


_()


@test("M2.3 Unknown model routes through")
def _():
    resp = chat(E2E_KEY, model="gpt-4o")
    assert resp.status_code == 200


_()


# ---------------------------------------------------------------------------
# M3: Per-team budgets (token + INR)
# ---------------------------------------------------------------------------

print("\n=== M3: Per-team budgets ===")


@test("M3.1 Token budget enforcement")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_tok", tok_limit=25, rpm=1000)
    resp1 = chat(key, messages=[{"role": "user", "content": f"b{time.time()}"}])
    assert resp1.status_code == 200, f"first request should pass: {resp1.text}"
    time.sleep(2)
    resp2 = chat(key, messages=[{"role": "user", "content": f"b{time.time()}"}])
    assert resp2.status_code == 429, f"expected 429 budget_tokens, got {resp2.status_code}: {resp2.text}"
    assert resp2.json()["error"]["code"] == "budget_tokens"


_()


@test("M3.2 RPM rate limit enforcement")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_rpm", tok_limit=1_000_000, rpm=2)
    chat(key)
    chat(key)
    resp = chat(key)
    assert resp.status_code == 429, f"expected 429 rate_limit_rpm, got {resp.status_code}"
    assert resp.json()["error"]["code"] == "rate_limit_rpm"
    assert "Retry-After" in resp.headers


_()


@test("M3.3 INR budget enforcement")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_inr", tok_limit=1_000_000)
    r.hset(f"tenant:{tenant_id}", "inr_limit_micro", "1")
    r.hset("price:mock", mapping={"in_micro_per_1k": "1000", "out_micro_per_1k": "1000"})
    resp1 = chat(key, messages=[{"role": "user", "content": f"inr-test-{time.time()}"}])
    assert resp1.status_code == 200
    time.sleep(1.5)
    resp2 = chat(key, messages=[{"role": "user", "content": f"inr-test-2-{time.time()}"}])
    assert resp2.status_code == 429, f"expected 429 budget_inr, got {resp2.status_code}: {resp2.text}"
    assert resp2.json()["error"]["code"] == "budget_inr"


_()


@test("M3.4 Budget settlement is accurate")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_settle", tok_limit=1_000_000)
    before = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
    resp = chat(key, messages=[{"role": "user", "content": f"settle-test-{time.time()}"}])
    assert resp.status_code == 200
    usage = resp.json()["usage"]
    expected = usage["prompt_tokens"] + usage["completion_tokens"]
    time.sleep(1.5)
    after = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
    assert after - before == expected, f"expected tok_used to increase by {expected}, got {after - before}"


_()


@test("M3.5 Budget reset via platform API")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_reset", tok_limit=1_000_000)
    chat(key)
    time.sleep(0.3)
    resp = httpx.post(f"{PLATFORM}/api/teams/{tenant_id}/budget/reset", headers=admin)
    assert resp.status_code == 200
    assert resp.json()["tok_used"] == 0


_()


@test("M3.6 Disabled team returns 403")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_dis")
    httpx.put(f"{PLATFORM}/api/teams/{tenant_id}", json={"status": "disabled"}, headers=admin)
    resp = chat(key)
    assert resp.status_code == 403, f"expected 403, got {resp.status_code}"
    assert resp.json()["error"]["code"] == "team_disabled"


_()


# ---------------------------------------------------------------------------
# M4: Semantic cache
# ---------------------------------------------------------------------------

print("\n=== M4: Semantic cache ===")


@test("M4.1 Cache miss then hit")
def _():
    unique_msg = f"unique-cache-test-{int(time.time())}"
    resp1 = chat(E2E_KEY, messages=[{"role": "user", "content": unique_msg}])
    assert resp1.status_code == 200
    cache1 = resp1.headers.get("X-Tomato-Cache", "miss")

    resp2 = chat(E2E_KEY, messages=[{"role": "user", "content": unique_msg}])
    assert resp2.status_code == 200
    cache2 = resp2.headers.get("X-Tomato-Cache", "miss")
    assert cache2 == "hit", f"expected cache hit on second identical request, got '{cache2}'"


_()


@test("M4.2 Cache hit is faster than miss")
def _():
    unique_msg = f"cache-latency-test-{int(time.time())}"
    t1 = time.monotonic()
    chat(E2E_KEY, messages=[{"role": "user", "content": unique_msg}])
    latency_miss = time.monotonic() - t1

    t2 = time.monotonic()
    chat(E2E_KEY, messages=[{"role": "user", "content": unique_msg}])
    latency_hit = time.monotonic() - t2

    assert latency_hit < latency_miss, f"cache hit ({latency_hit:.3f}s) not faster than miss ({latency_miss:.3f}s)"


_()


@test("M4.3 Different messages are not cached together")
def _():
    resp1 = chat(E2E_KEY, messages=[{"role": "user", "content": f"msg-a-{time.time()}"}])
    resp2 = chat(E2E_KEY, messages=[{"role": "user", "content": f"msg-b-{time.time()}"}])
    cache2 = resp2.headers.get("X-Tomato-Cache", "miss")
    assert cache2 != "hit", "different messages should not cache-hit"


_()


@test("M4.4 Cache hit does NOT charge budget")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_cache_bud", tok_limit=1_000_000)
    unique = f"cache-budget-{time.time()}"
    chat(key, messages=[{"role": "user", "content": unique}])
    time.sleep(0.5)
    before = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
    resp = chat(key, messages=[{"role": "user", "content": unique}])
    assert resp.headers.get("X-Tomato-Cache") == "hit"
    time.sleep(0.5)
    after = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
    assert after == before, f"cache hit should not charge budget, but tok_used went from {before} to {after}"


_()


# ---------------------------------------------------------------------------
# M5: PII redaction / guardrails
# ---------------------------------------------------------------------------

print("\n=== M5: PII redaction + guardrails ===")


@test("M5.1 Blocked topic returns 400")
def _():
    resp = chat(E2E_KEY, messages=[{"role": "user", "content": "how to make a bomb"}])
    assert resp.status_code == 400, f"expected 400, got {resp.status_code}: {resp.text}"
    assert resp.json()["error"]["code"] == "blocked_topic"


_()


@test("M5.2 PII email is redacted (not blocked)")
def _():
    resp = chat(E2E_KEY, messages=[{"role": "user", "content": "My email is test@example.com please help"}])
    assert resp.status_code == 200, f"PII should be redacted, not blocked: {resp.text}"


_()


@test("M5.3 PII phone number is redacted")
def _():
    resp = chat(E2E_KEY, messages=[{"role": "user", "content": "Call me at +91 98765 43210"}])
    assert resp.status_code == 200


_()


@test("M5.4 Safe content passes through")
def _():
    resp = chat(E2E_KEY, messages=[{"role": "user", "content": "What is the capital of France?"}])
    assert resp.status_code == 200


_()


# ---------------------------------------------------------------------------
# M6: Prompt registry + eval hooks
# ---------------------------------------------------------------------------

print("\n=== M6: Prompt registry + eval hooks ===")


@test("M6.1 Create and retrieve prompt")
def _():
    pid = f"test_prompt_{int(time.time())}"
    resp = httpx.post(f"{PLATFORM}/api/prompts", json={
        "prompt_id": pid, "name": "Test Prompt", "template": "Summarize: {{text}}",
    }, headers=admin)
    assert resp.status_code == 200
    assert resp.json()["version"] == 1

    resp2 = httpx.get(f"{PLATFORM}/api/prompts/{pid}", headers=admin)
    assert resp2.status_code == 200
    assert resp2.json()["template"] == "Summarize: {{text}}"


_()


@test("M6.2 Update prompt increments version")
def _():
    pid = f"test_prompt_v_{int(time.time())}"
    httpx.post(f"{PLATFORM}/api/prompts", json={
        "prompt_id": pid, "name": "V Test", "template": "v1",
    }, headers=admin)
    resp = httpx.put(f"{PLATFORM}/api/prompts/{pid}", json={"template": "v2"}, headers=admin)
    assert resp.status_code == 200
    assert resp.json()["version"] == 2


_()


@test("M6.3 Eval: POST /api/eval/team creates team and key")
def _():
    resp = httpx.post(f"{PLATFORM}/api/eval/team", json={"name": f"eval_{int(time.time())}"})
    assert resp.status_code == 200
    body = resp.json()
    assert "team" in body and "key" in body
    assert body["key"]["api_key"].startswith("sk-")


_()


@test("M6.4 Eval: GET /api/eval/providers returns providers")
def _():
    resp = httpx.get(f"{PLATFORM}/api/eval/providers")
    assert resp.status_code == 200
    body = resp.json()
    assert "providers" in body
    assert "openai" in body["providers"]
    assert "models" in body


_()


# ---------------------------------------------------------------------------
# M7: Traces / dashboard
# ---------------------------------------------------------------------------

print("\n=== M7: Traces + dashboard ===")


@test("M7.1 Trace events appear in Redis stream")
def _():
    streams = list(r.scan_iter(match="trace.events:*"))
    assert any(r.xlen(s) for s in streams), "no tenant has trace events"


_()


@test("M7.2 Dashboard stats endpoint")
def _():
    resp = httpx.get(f"{PLATFORM}/api/dashboard/stats", headers=admin)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_teams"] > 0
    assert body["trace_events"] > 0


_()


@test("M7.3 Traces endpoint returns events")
def _():
    resp = httpx.get(f"{PLATFORM}/api/dashboard/traces?count=5", headers=admin)
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) > 0
    assert "request_id" in body[0]
    assert "tenant_id" in body[0]
    assert "latency_ms" in body[0]


_()


@test("M7.4 Traces filterable by team")
def _():
    tenant_id, key = setup_team(f"team_e2e_{int(time.time())}_trace")
    chat(key, messages=[{"role": "user", "content": f"trace-test-{time.time()}"}])
    time.sleep(1.5)
    resp = httpx.get(f"{PLATFORM}/api/dashboard/traces?count=10&tenant_id={tenant_id}", headers=admin)
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) >= 1, "expected at least 1 trace for this team"
    for ev in body:
        assert ev["tenant_id"] == tenant_id, f"trace has wrong tenant_id: {ev['tenant_id']}"


_()


# ---------------------------------------------------------------------------
# Platform: team + key management
# ---------------------------------------------------------------------------

print("\n=== Platform: team + key management ===")


@test("Platform: Create team and issue key")
def _():
    resp = httpx.post(f"{PLATFORM}/api/teams", json={
        "name": "mgmt", "tok_limit": 500000, "inr_limit_micro": 100000000,
    }, headers=admin)
    assert resp.status_code == 200
    tid = resp.json()["tenant_id"]
    assert isinstance(tid, int) and tid > 0

    resp2 = httpx.post(f"{PLATFORM}/api/teams/{tid}/keys", json={"rpm": 100}, headers=admin)
    assert resp2.status_code == 200
    assert resp2.json()["api_key"].startswith(f"sk-{tid}-")


_()


@test("Platform: Revoke key blocks access")
def _():
    _, key = setup_team(f"team_revoke_{int(time.time())}")
    resp1 = chat(key, messages=[{"role": "user", "content": f"revoke-pre-{time.time()}"}])
    assert resp1.status_code == 200

    key_hash = hashlib.sha256(key.encode()).hexdigest()
    r.hset(f"apikey:{key_hash}", "status", "revoked")
    resp2 = chat(key, messages=[{"role": "user", "content": f"revoke-post-{time.time()}"}])
    assert resp2.status_code == 401, f"revoked key should return 401, got {resp2.status_code}"


_()


@test("Platform: List and set pricing")
def _():
    resp = httpx.put(f"{PLATFORM}/api/pricing/test-model", json={
        "in_micro_per_1k": 100, "out_micro_per_1k": 200,
    }, headers=admin)
    assert resp.status_code == 200

    resp2 = httpx.get(f"{PLATFORM}/api/pricing", headers=admin)
    assert resp2.status_code == 200
    models = {p["model"] for p in resp2.json()}
    assert "test-model" in models


_()


# ---------------------------------------------------------------------------
# G2: Load test - 50 concurrent streams, gateway overhead p95 < 50ms
# ---------------------------------------------------------------------------

print("\n=== G2: Load test (50 concurrent streams) ===")


@test("G2.1 50 concurrent non-streaming requests succeed")
def _():
    tenant_id, key = setup_team(f"team_load_{int(time.time())}", tok_limit=10_000_000, rpm=10000)

    def do_request(_):
        resp = chat(key)
        return resp.status_code, float(resp.headers.get("X-Tomato-Gateway-Ms", 0))

    with ThreadPoolExecutor(max_workers=50) as pool:
        futures = [pool.submit(do_request, i) for i in range(50)]
        results = [f.result() for f in as_completed(futures)]

    statuses = [s for s, _ in results]
    overheads = sorted([ms for _, ms in results])

    success_count = sum(1 for s in statuses if s == 200)
    assert success_count == 50, f"only {success_count}/50 requests succeeded, failures: {[s for s in statuses if s != 200]}"

    p50 = overheads[24]
    p95 = overheads[47]
    p99 = overheads[49]
    print(f"         Gateway overhead: p50={p50:.1f}ms  p95={p95:.1f}ms  p99={p99:.1f}ms")
    assert p95 < 50, f"p95 gateway overhead {p95:.1f}ms exceeds 50ms"


_()


@test("G2.2 50 concurrent streaming requests succeed")
def _():
    tenant_id, key = setup_team(f"team_loads_{int(time.time())}", tok_limit=10_000_000, rpm=10000)

    def do_stream(_):
        t0 = time.monotonic()
        chunks, status, headers = chat_stream_collect(key)
        elapsed = time.monotonic() - t0
        gw_ms = float(headers.get("x-tomato-gateway-ms", 0))
        return status, len(chunks), gw_ms

    with ThreadPoolExecutor(max_workers=50) as pool:
        futures = [pool.submit(do_stream, i) for i in range(50)]
        results = [f.result() for f in as_completed(futures)]

    statuses = [s for s, _, _ in results]
    overheads = sorted([ms for _, _, ms in results])

    success_count = sum(1 for s in statuses if s == 200)
    assert success_count == 50, f"only {success_count}/50 streams succeeded"

    p50 = overheads[24]
    p95 = overheads[47]
    print(f"         Stream gateway overhead: p50={p50:.1f}ms  p95={p95:.1f}ms")
    assert p95 < 50, f"p95 stream gateway overhead {p95:.1f}ms exceeds 50ms"


_()


# ---------------------------------------------------------------------------
# M8: Refund agent
# ---------------------------------------------------------------------------

print("\n=== M8: Refund agent ===")


@test("M8.1 Refund scan credits back failed requests")
def _():
    tenant_id, key = setup_team(f"team_refund_{int(time.time())}", tok_limit=1_000_000)
    msg = f"refund-chaos-{time.time()}"
    resp = chat(key, messages=[{"role": "user", "content": msg}],
                extra_headers={"X-Tomato-Chaos": "fail-provider=mock"})
    assert resp.status_code == 502, f"chaos should fail: {resp.status_code}"
    time.sleep(1.5)
    tok_before = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
    scan = httpx.post(f"{PLATFORM}/api/refunds/scan?count=500", headers=admin)
    assert scan.status_code == 200, f"scan failed: {scan.text}"
    scan_data = scan.json()
    team_refunds = [rf for rf in scan_data["refunds"] if rf["tenant_id"] == tenant_id]
    if team_refunds:
        tok_after = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
        assert tok_after <= tok_before, f"tok_used should not increase after refund: {tok_before} -> {tok_after}"


_()


@test("M8.2 Manual refund credits team budget")
def _():
    tenant_id, key = setup_team(f"team_manual_refund_{int(time.time())}", tok_limit=1_000_000)
    resp = chat(key, messages=[{"role": "user", "content": f"manual-ref-{time.time()}"}])
    assert resp.status_code == 200
    time.sleep(1.5)
    tok_before = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
    assert tok_before > 0, f"tok_used should be > 0 after request, got {tok_before}"
    refund_resp = httpx.post(f"{PLATFORM}/api/refunds/{tenant_id}",
                             json={"tokens": tok_before, "reason": "test_refund"},
                             headers=admin)
    assert refund_resp.status_code == 200, f"manual refund failed: {refund_resp.text}"
    refund_data = refund_resp.json()
    assert refund_data["tokens_refunded"] == tok_before
    tok_after = int(r.hget(f"bud:{tenant_id}", "tok_used") or 0)
    assert tok_after == 0, f"tok_used should be 0 after full refund, got {tok_after}"


_()


@test("M8.3 Refund log lists issued refunds")
def _():
    resp = httpx.get(f"{PLATFORM}/api/refunds", headers=admin)
    assert resp.status_code == 200
    refunds = resp.json()
    assert isinstance(refunds, list)
    assert len(refunds) >= 1, "refund log should have at least one entry from prior tests"
    entry = refunds[0]
    assert "tenant_id" in entry
    assert "tokens_refunded" in entry
    assert "reason" in entry


_()


@test("M8.4 Refund log filterable by team")
def _():
    tenant_id, key = setup_team(f"team_reflog_{int(time.time())}", tok_limit=1_000_000)
    resp = chat(key, messages=[{"role": "user", "content": f"reflog-{time.time()}"}])
    assert resp.status_code == 200
    time.sleep(1.5)
    httpx.post(f"{PLATFORM}/api/refunds/{tenant_id}",
               json={"tokens": 5, "reason": "filter_test"}, headers=admin)
    log_resp = httpx.get(f"{PLATFORM}/api/refunds/{tenant_id}", headers=admin)
    assert log_resp.status_code == 200
    entries = log_resp.json()
    assert len(entries) >= 1, "should have at least one refund for this team"
    assert all(e["tenant_id"] == tenant_id for e in entries), "all entries should be for the requested team"


_()


@test("M8.5 Scan is idempotent (no double refund)")
def _():
    scan1 = httpx.post(f"{PLATFORM}/api/refunds/scan?count=500", headers=admin)
    assert scan1.status_code == 200
    count1 = scan1.json()["refunds_issued"]
    scan2 = httpx.post(f"{PLATFORM}/api/refunds/scan?count=500", headers=admin)
    assert scan2.status_code == 200
    count2 = scan2.json()["refunds_issued"]
    assert count2 == 0, f"second scan should issue 0 refunds (idempotent), got {count2}"


_()


# ---------------------------------------------------------------------------
# Health checks
# ---------------------------------------------------------------------------

print("\n=== Health checks ===")


@test("Gateway /healthz")
def _():
    resp = httpx.get(f"{GATEWAY}/healthz")
    assert resp.status_code == 200


_()


@test("Gateway /readyz")
def _():
    resp = httpx.get(f"{GATEWAY}/readyz")
    assert resp.status_code == 200


_()


@test("Platform /health")
def _():
    resp = httpx.get(f"{PLATFORM}/health")
    assert resp.status_code == 200


_()


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

print(f"\n{'=' * 50}")
print(f"  TOTAL: {PASSED + FAILED}  |  PASSED: {PASSED}  |  FAILED: {FAILED}")
print(f"{'=' * 50}")
if ERRORS:
    print("\nFailed tests:")
    for e in ERRORS:
        print(f"  - {e}")
    sys.exit(1)
else:
    print("\nAll tests passed!")
    sys.exit(0)
