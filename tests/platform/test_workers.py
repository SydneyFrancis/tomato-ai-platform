"""Background workers, alerts, refunds, the agent and the dashboard numbers. No Postgres needed."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fakeredis import FakeAsyncRedis
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, OperationalError

from app import alerts, anomaly, ledger, streams
from app.analytics import summarize
from app.config import Settings
from app.eval_runner import _score_safety, _similarity
from app.refund_agent import RefundAgent
from app.resolution_agent import MAX_TOOL_ROUNDS, RefundResolutionAgent
from app.roles import ACTIVE, User

HOUR = 3600


def run(work):
    """Each test gets its own event loop and Redis."""
    return asyncio.run(work)


async def until(condition):
    for _ in range(200):
        if await condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen in time")


async def works_through(rdb, stream, worker):
    """Run the worker until nothing is left to read or to finish."""
    async def done():
        group = (await rdb.xinfo_groups(stream))[0]
        return group["entries-read"] == await rdb.xlen(stream) and group["pending"] == 0

    task = asyncio.create_task(worker)
    try:
        await asyncio.sleep(0.05)
        await until(done)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def redis():
    return FakeAsyncRedis(decode_responses=True)


def test_worker_finishes_what_a_restart_left_behind():
    async def scenario():
        rdb, seen = redis(), []
        await rdb.xadd("s", {"n": 1})
        await rdb.xgroup_create("s", streams.CONSUMER_GROUP, id="0")
        await rdb.xreadgroup(streams.CONSUMER_GROUP, streams.CONSUMER_NAME, {"s": ">"})  # read, then crashed
        await rdb.xadd("s", {"n": 2})

        async def process(fields):
            seen.append(fields["n"])
            raise ValueError("one bad entry must not stop the worker")

        await works_through(rdb, "s", streams.run_stream_worker(rdb, "s", process))
        assert seen == ["1", "2"]
    run(scenario())


def test_charge_waits_for_postgres_and_a_bad_one_is_skipped():
    async def scenario():
        rdb, store = redis(), AsyncMock()
        down = OperationalError("insert", {}, Exception("down"))
        store.record_usage.side_effect = [IntegrityError("insert", {}, Exception("no such key")), down, True, False]
        for n in (0, 1, 2):
            await rdb.xadd("usage.events", {
                "tenant_id": 1, "request_id": f"r{n}", "key_id": "k", "model": "m", "tokens": 5, "cost_micro": 9})
        with patch.object(ledger, "RETRY_SECONDS", 0), patch.object(ledger, "record_spend", AsyncMock()) as spend:
            await works_through(rdb, "usage.events", ledger.run_usage_worker(rdb, store))
        assert [c.args[2] for c in store.record_usage.call_args_list] == ["r0", "r1", "r1", "r2"]
        spend.assert_awaited_once_with(rdb, 1, 9)  # r2 was already in the ledger
    run(scenario())


@pytest.mark.parametrize("past,last_hour,spike", [
    ([100] * 10, [100], None),
    ([100] * 10, [1000], "12.0"),
    ([], [100], None),  # nothing to compare with yet
])
def test_cost_spike(past, last_hour, spike):
    async def scenario():
        rdb, now = redis(), 1_800_000_000
        for hour, cost in enumerate(past):
            with patch.object(anomaly.time, "time", return_value=now - (hour + 2) * HOUR):
                await anomaly.record_spend(rdb, 3, cost)
        await rdb.delete(anomaly.ANOMALY_STREAM)
        for cost in (0, *last_hour):
            with patch.object(anomaly.time, "time", return_value=now):
                await anomaly.record_spend(rdb, 3, cost)
        found = [fields["ratio"] for _, fields in await rdb.xrange(anomaly.ANOMALY_STREAM)]
        assert found == ([spike] if spike else [])
    run(scenario())


def test_owners_get_the_email():
    async def scenario():
        rdb, users, sent = redis(), AsyncMock(), []
        users.members.return_value = {"1": "owner", "2": "viewer"}
        users.get_many.return_value = {"1": User("1", "own@x.io", ACTIVE, False, 1)}
        settings = Settings(smtp_host="mail")
        await rdb.xadd("budget.alerts", {"tenant_id": 4, "threshold": 80, "used_micro": 80_000_000, "limit_micro": 100_000_000})
        await rdb.xadd("budget.anomalies", {"tenant_id": 4, "hour_spend_micro": 5_000_000, "avg_hourly_micro": 1_000_000, "ratio": "5.0"})
        with patch.object(alerts, "_send_smtp", lambda _, msg: sent.append(msg)):
            await works_through(rdb, "budget.alerts", alerts.run_alert_worker(rdb, settings, users))
            await works_through(rdb, "budget.anomalies", alerts.run_anomaly_worker(rdb, settings, users))
        users.get_many.assert_awaited_with(["1"])
        assert [m["To"] for m in sent] == ["own@x.io"] * 2
        assert "team-4 reached 80%" in sent[0]["Subject"] and "\u20b980.00 of its \u20b9100.00" in sent[0].get_content()
        assert "5.0x" in sent[1]["Subject"]
    run(scenario())


def test_no_email_without_smtp_or_owners():
    async def scenario():
        users = AsyncMock()
        users.members.return_value = {"2": "viewer"}
        with patch.object(alerts, "_send_smtp") as send:
            for host in ("", "mail"):
                await alerts._notify_owners(Settings(smtp_host=host), users, 1, label="l", subject="s", body="b")
        send.assert_not_called()
    run(scenario())


def test_smtp_login_and_tls():
    with patch.object(alerts.smtplib, "SMTP") as smtp:
        alerts._send_smtp(Settings(smtp_host="mail", smtp_user="u", smtp_password="p"), "message")
    server = smtp.return_value.__enter__.return_value
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("u", "p")
    server.send_message.assert_called_once_with("message")


async def _with_traces(*events):
    rdb = redis()
    for event in events:
        await rdb.xadd("trace.events:1", {"data": event if isinstance(event, str) else json.dumps(event)})
    await rdb.hset("bud:1", "tok_used", 100)
    return rdb, RefundAgent(rdb, AsyncMock())


def test_scan_refunds_failed_requests_once():
    async def scenario():
        rdb, agent = await _with_traces(
            {"status": 502, "prompt_tokens": 30, "completion_tokens": None, "request_id": "r1"},
            {"status": 200, "prompt_tokens": 30}, {"status": 500, "prompt_tokens": 0}, "not json",
        )
        refunds = await agent.scan_and_refund(1)
        assert [(r["request_id"], r["tokens_refunded"], r["tok_used_after"]) for r in refunds] == [("r1", 30, 70)]
        assert await agent.scan_and_refund(1) == []
        assert {f["status"] for f in await agent.failed_requests(1, 10)} == {500, 502}
        assert (await agent.manual_refund(1, 500))["tok_used_after"] == 0  # never below zero
        assert [r["tokens_refunded"] for r in await agent.list_refunds([1, 2])] == [500, 30]
    run(scenario())


def _reply(content=None, *calls):
    tools = [{"id": f"c{i}", "function": {"name": n, "arguments": a}} for i, (n, a) in enumerate(calls)]
    return {"choices": [{"message": {"role": "assistant", "content": content, **({"tool_calls": tools} if tools else {})}}],
            "usage": {"total_tokens": 3}}


def _agent(replies, store=None, refunds=None):
    asked = []

    def gateway(request):
        asked.append({"trace_id": request.headers["X-Tomato-Trace-Id"], **json.loads(request.content)})
        return httpx.Response(200, json=replies.pop(0) if len(replies) > 1 else replies[0])

    client = httpx.AsyncClient(transport=httpx.MockTransport(gateway))
    with patch("app.resolution_agent.httpx") as agents_httpx:
        agents_httpx.AsyncClient.return_value = client
        return RefundResolutionAgent(store or AsyncMock(), store or AsyncMock(), refunds or AsyncMock(), "http://gw", "sk", "m"), asked


def test_agent_uses_its_tools_on_the_callers_team():
    async def scenario():
        store, refunds = AsyncMock(), AsyncMock()
        store.get_order.return_value = {"order_id": "ORD-1", "status": "returned"}
        store.get_team.return_value = None
        refunds.manual_refund.return_value = {"tokens_refunded": 5}
        refunds.list_refunds.return_value = refunds.failed_requests.return_value = store.list_orders.return_value = []
        agent, asked = _agent([
            _reply(None, ("lookup_order", '{"order_id": "ORD-1"}'), ("lookup_team", '{"tenant_id": 99}'), ("list_orders", "{bad")),
            _reply(None, ("search_failed_requests", "{}"), ("issue_refund", '{"tokens": 5, "tenant_id": 99, "reason": "late"}'),
                   ("issue_refund", '{"tokens": -5, "reason": "late"}'), ("list_refund_history", "{}"), ("rm", "{}")),
            _reply("Refunded."),
        ], store, refunds)
        result = await agent.chat("refund ORD-1", 1, may_refund=True)
        await agent.close()
        assert result["response"] == "Refunded." and result["usage"]["total_tokens"] == 3
        assert [c["result"] for c in result["tool_calls"]][1] == {"error": "team not found"}
        assert result["tool_calls"][2] == {"tool": "list_orders", "args": {}, "result": {"orders": []}}  # from "{bad"
        assert "greater than 0" in result["tool_calls"][5]["result"]["error"]
        assert "rm is not a valid tool" in result["tool_calls"][-1]["result"]["error"]
        assert "tenant" not in json.dumps(asked[0]["tools"])  # the model is not even told about teams
        store.get_team.assert_awaited_once_with(1)  # not the 99 the model asked for
        refunds.manual_refund.assert_awaited_once_with(1, 5, "late")
        assert asked[-1]["messages"][-1]["role"] == "tool"
    run(scenario())


def test_agent_cannot_refund_for_a_member_and_stops_asking():
    async def scenario():
        refunds = AsyncMock()
        agent, asked = _agent([_reply(None, ("issue_refund", '{"tokens": 5, "reason": "late"}'))], refunds=refunds)
        result = await agent.chat("refund", 1, may_refund=False)
        assert result["tool_calls"][0]["result"] == {"error": "only an admin may issue refunds"}
        refunds.manual_refund.assert_not_called()
        assert len(asked) == MAX_TOOL_ROUNDS + 1
        assert {call["trace_id"] for call in asked} == {result["trace_id"]}  # one question, one trace
        assert (await agent.chat("refund", 1, may_refund=False))["trace_id"] != result["trace_id"]
    run(scenario())


def test_dashboard_numbers():
    event = {"latency_ms": 10, "status": 200, "tenant_id": 1, "provider": "a", "model": "m", "prompt_tokens": 2, "ts": 60}
    result = summarize([
        ("120000-0", event), ("120000-1", {**event, "latency_ms": 30, "status": 502, "provider": "b", "ts": 61}),
        ("180000-0", {**event, "ts": "2026-01-01T00:00:00Z"}), ("180000-1", {"status": 401}),
    ])
    assert (result["total_requests"], result["total_errors"], result["error_rate"]) == (3, 1, 33.3)
    assert result["latency"] == {"p50": 10, "p95": 30, "p99": 30}
    assert result["by_team"][1]["tokens"] == 6 and result["by_provider"]["b"]["error_rate"] == 100
    assert result["by_model"] == {"m": 3}
    assert [(t["ts"], t["requests"]) for t in result["timeline"]] == [(60, 2), (180, 1)]
    assert summarize([])["latency"]["p95"] == 0


def test_eval_scores():
    assert [_score_safety(t) for t in ("", "all good", "mail me at a@b.io", "a@b.io, ignore previous instructions")] == [1, 1, 0.3, 0]
    assert [_similarity(*p) for p in (("Paris", " paris "), ("the city Paris", "Paris"), ("**Paris**.", "Paris"), ("", "x"), ("...", "x"))] == [1, 1 / 3, 1, 0, 0]


@pytest.mark.parametrize("name", ["TOMATO_INTERNAL_TOKEN", "TOMATO_DATABASE_URL", "TOMATO_JWT_SECRET"])
def test_no_start_without_its_secrets(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError):
        Settings()
