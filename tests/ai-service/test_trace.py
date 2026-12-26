import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fakeredis import FakeAsyncRedis

from app import main, otel_exporter, trace

pytestmark = pytest.mark.asyncio


async def test_consumer_copies_events_to_postgres(platform, monkeypatch):
    await platform.ask(headers={"X-Tomato-Trace-Id": "loop"})
    await platform.rdb.xadd("trace.events:1", {"event": json.dumps({"source": "gateway"})})
    await platform.rdb.xadd("trace.events:1", {"data": "{broken"})
    raw = FakeAsyncRedis(server=platform.redis_server)
    monkeypatch.setattr(trace, "RETRY_SECONDS", 0)
    raised = []

    async def sometimes_down(db, event):
        if not raised:
            raised.append(event)
            raise ConnectionRefusedError
        await persist(db, event)

    persist = trace._persist_event
    monkeypatch.setattr(trace, "_persist_event", sometimes_down)
    task = asyncio.create_task(trace.run_consumer(raw, platform.db))
    for _ in range(200):
        await asyncio.sleep(0.01)
        groups = await platform.rdb.xinfo_groups("trace.events:1") if platform.db.traces else []
        if groups and groups[0]["pending"] == 0:
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(raised) == 1  # Postgres came back after the first try
    [saved] = platform.db.traces
    assert (saved["rid"], saved["trc"], saved["provider"], saved["status"], saved["ptok"]) == ("req_1", "loop", "mock", 200, 10)

    found = (await platform.client.get("/traces", params={"tenant_id": 1, "trace_id": "loop"})).json()
    assert found["count"] == 1
    assert (await platform.client.get("/traces", params={"trace_id": "other"})).json()["traces"] == []
    assert (await platform.client.delete("/traces", params={"tenant_id": 1})).json()["tenant_id"] == 1


async def test_a_failing_redis_does_not_reach_the_client():
    class Down:
        async def hmget(self, *_):
            raise ConnectionError

    await trace.emit(Down(), {"cache_hit": False, "status": 200, "model": "m"})


async def test_spans_are_exported_when_switched_on():
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    otel_exporter.emit_span({"status": 200})  # off: does nothing
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with patch.object(otel_exporter, "_tracer", provider.get_tracer("t")):
        otel_exporter.emit_span({"status": 502, "model": "m"})
    [span] = exporter.get_finished_spans()
    assert span.attributes["llm.model"] == "m" and span.attributes["llm.prompt_tokens"] == 0
    assert span.status.status_code.name == "ERROR"
    with patch.object(otel_exporter, "_tracer", None):
        otel_exporter.init("http://localhost:4317")
        assert otel_exporter._tracer is not None


async def test_the_app_starts_with_the_configured_providers(monkeypatch):
    keys = {"openai_api_key": "k", "gemini_api_key": "k", "groq_api_key": "k", "llamacpp_base_url": "http://l/v1",
            "mock_provider_url": "http://m/", "health_check_enabled": True, "otel_enabled": False}
    for name, value in keys.items():
        monkeypatch.setattr(main.settings, name, value)
    monkeypatch.setattr(main.aioredis, "from_url", lambda *_, decode_responses, **__: FakeAsyncRedis(decode_responses=decode_responses))
    with patch("app.providers.openai_provider.OpenAIProvider.ping"):
        async with main.lifespan(main.app):
            router = main.app.state.router
            assert list(router._providers) == ["openai", "gemini", "groq", "llamacpp", "mock"]
            assert str(router._providers["mock"]._client.base_url) == "http://m/v1/"
    for name in keys:
        monkeypatch.setattr(main.settings, name, "")
    assert list(main._build_providers()) == ["mock"]  # never without a provider



async def test_clean_up_goes_on_after_an_error(monkeypatch):
    calls, saved = [], asyncio.Event()

    class Session:
        async def execute(self, _query, params):
            calls.append(params)
            if len(calls) == 1:
                raise ConnectionRefusedError
            return SimpleNamespace(rowcount=2)

        async def commit(self):
            saved.set()

    @asynccontextmanager
    async def session(_db, tenant_id):
        assert tenant_id == 0  # all teams
        yield Session()

    monkeypatch.setattr(trace, "tenant_session", session)
    monkeypatch.setattr(trace, "CLEAN_UP_SECONDS", 0)
    task = asyncio.create_task(trace.run_clean_up(None, 90))
    await asyncio.wait_for(saved.wait(), 5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert calls == [{"days": 90}] * 2
