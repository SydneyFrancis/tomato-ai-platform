"""The MCP endpoint and its tools, on an in-memory Redis.

The SQL tools also need a Postgres with the schema applied. They only read from it:
TEST_POSTGRES=localhost:5432 python -m pytest tests/mcp-service
"""

import json
import os
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.config import Settings
from app.database import create_engine, create_session_factory
from app.tools import TOOLS, _validate_sql

TEST_POSTGRES = os.getenv("TEST_POSTGRES", "")
DSN = f"postgresql://tomato_readonly:localdev@{TEST_POSTGRES}/tomato"
AUTH = {"Authorization": "Bearer secret"}
needs_postgres = pytest.mark.skipif(not TEST_POSTGRES, reason="TEST_POSTGRES is not set")


@pytest.fixture
def client():
    rdb = FakeAsyncRedis(decode_responses=True)

    @asynccontextmanager
    async def connect(*_):
        engine = create_engine(DSN)
        yield create_session_factory(engine), rdb
        await engine.dispose()

    with patch("app.main.connect", connect), TestClient(main.app, headers=AUTH) as c:
        c.rdb = rdb
        yield c


def call(client, tool, **arguments):
    return client.post(f"/tools/{tool}", json=arguments).json()


def add_traces(client, *traces):
    for tenant, trace in traces:
        client.portal.call(client.rdb.hset, "tenants", str(tenant), "")
        client.portal.call(client.rdb.xadd, f"trace.events:{tenant}", {"data": trace if isinstance(trace, str) else json.dumps(trace)})


def test_token_is_required(client):
    assert client.get("/health", headers={"Authorization": ""}).status_code == 200
    for path in ("/tools/list_tables", "/mcp"):
        assert client.post(path, json={}, headers={"Authorization": ""}).status_code == 401
        assert client.post(path, json={}, headers={"Authorization": "Bearer guess"}).status_code == 403


def test_mcp_protocol(client):
    def rpc(method, **params):
        return client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params}).json()

    assert rpc("initialize")["result"]["serverInfo"]["name"] == "tomato-mcp"
    assert rpc("notifications/initialized")["result"] == {}
    assert rpc("nope")["error"]["code"] == -32601
    listed = rpc("tools/list")["result"]["tools"]
    assert [t["name"] for t in listed] == [t["name"] for t in client.get("/tools").json()["tools"]] and "inputSchema" in listed[0]
    found = rpc("tools/call", name="get_traces", arguments={"count": 5})
    assert json.loads(found["result"]["content"][0]["text"])["count"] == 0
    assert call(client, "nope") == {"error": "unknown tool: nope"}


def test_trace_filters(client):
    base = {"model": "m", "provider": "a", "status": 200, "latency_ms": 10, "prompt_preview": "Refund ORDER 1", "trace_id": "t1"}
    add_traces(client, (1, base), (2, {**base, "status": 502, "latency_ms": 30, "provider": "b", "trace_id": "t2", "response_preview": None}), (1, "{broken"))
    assert call(client, "get_traces")["count"] == 2
    for wanted, count in (
        ({"tenant_id": 1}, 1), ({"status_code": 502}, 1), ({"provider": "a"}, 1), ({"model": "x"}, 0), ({"trace_id": "t2"}, 1),
        ({"prompt_contains": "order"}, 2), ({"response_contains": "x"}, 0), ({"count": 1}, 1), ({"since_seconds": 60}, 2),
    ):
        assert call(client, "get_traces", **wanted)["count"] == count, wanted
    stats = call(client, "get_analytics")
    assert (stats["total_requests"], stats["total_errors"], stats["error_rate"]) == (2, 1, 50)
    assert stats["latency"] == {"p50": 30, "p95": 30, "p99": 30} and stats["by_provider"] == {"a": 1, "b": 1}
    assert call(client, "get_analytics", tenant_id=9)["latency"]["p95"] == 0


@pytest.mark.parametrize("sql,problem", [
    ("SELECT 1", None), ("", "empty query"), ("SELECT 1; SELECT 2", "only one statement allowed"),
    ("DELETE FROM users", "only SELECT queries are allowed"), ("SELECT 1 INTO x", "blocked keyword: INTO"),
])
def test_only_reads_are_allowed(sql, problem):
    assert _validate_sql(sql) == problem


def test_required_arguments(client):
    assert "required" in call(client, "get_team_stats")["error"]
    assert "required" in call(client, "get_experiment_metrics", tenant_id=1)["error"]


@needs_postgres
def test_sql_tools(client):
    assert call(client, "sql_query", query="SELECT tenant_id FROM tenants WHERE tenant_id = 0")["rows"] == [{"tenant_id": 0}]
    assert call(client, "sql_query", query="SELECT tenant_id FROM tenants", tenant_id=999)["row_count"] == 0
    assert call(client, "sql_query", query="SELECT generate_series(1, 500)", limit=900)["row_count"] == 100
    assert "error" in call(client, "sql_query", query="SELECT nope")
    assert call(client, "sql_query", query="SELECT 1", tenant_id="x") == {"error": "tenant_id must be an integer"}
    setting = "SELECT current_setting('transaction_read_only') AS read_only"
    assert call(client, "sql_query", query=setting)["rows"] == [{"read_only": "on"}]
    assert {c["column"] for c in call(client, "list_tables")["tables"]["tenants"]} >= {"tenant_id", "name"}


@needs_postgres
def test_lookups(client):
    client.portal.call(lambda: client.rdb.hset("bud:0", mapping={"tok_used": 5}))
    assert call(client, "get_team_stats", tenant_id=0)["team"]["tok_used"] == 5
    assert "not found" in call(client, "get_team_stats", tenant_id=999)["error"]
    assert "not found" in call(client, "get_experiment_metrics", tenant_id=0, experiment_id="x")["error"]
    for run in ({}, {"run_id": "x"}):
        assert call(client, "get_eval_results", tenant_id=0, **run) == {"results": [], "count": 0}


def test_every_tool_is_described():
    assert len(TOOLS) == 8 and all(t.description and t.parameters["type"] == "object" for t in TOOLS.values())


@needs_postgres
def test_question_becomes_a_checked_query(client, monkeypatch):
    asked, new_client = [], httpx.AsyncClient

    def ask(sql):
        def ai_service(request):
            asked.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": sql}}]}) if sql else httpx.Response(503)

        transport = httpx.MockTransport(ai_service)
        monkeypatch.setattr("app.tools.httpx.AsyncClient", lambda **_: new_client(transport=transport))
        return client.post("/tools/nl_to_sql", json={"question": "how many teams?"}).json()

    answer = ask("```sql\nSELECT count(*) AS teams FROM tenants\n```")
    assert answer["generated_sql"] == "SELECT count(*) AS teams FROM tenants" and "error" not in answer
    assert asked[0].headers["X-Tomato-Internal-Token"] == "secret" and b"how many teams?" in asked[0].content
    assert "error" in ask("DELETE FROM tenants")  # the model's SQL gets the same checks
    assert "LLM generation failed" in ask(None)["error"]


@pytest.mark.parametrize("name", ["TOMATO_INTERNAL_TOKEN", "TOMATO_DATABASE_URL"])
def test_no_start_without_its_secrets(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError):
        Settings()
