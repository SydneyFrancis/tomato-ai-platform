"""The real app on an in-memory Redis, a fake Postgres and scripted providers."""

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
import pytest_asyncio
from fakeredis import FakeAsyncRedis, FakeServer

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "ai-service"))
os.environ["TOMATO_INTERNAL_TOKEN"] = "secret"
os.environ["TOMATO_DATABASE_URL"] = "postgresql://not-used"

from app import completions, main  # noqa: E402
from app.cache import SemanticCache  # noqa: E402
from app.completions import CompletionService  # noqa: E402
from app.config import FALLBACK_MODELS, MODEL_PREFIXES, TOOL_CALL_FIELDS  # noqa: E402
from app.providers.openai_provider import OpenAIProvider  # noqa: E402
from app.routing import Router  # noqa: E402

HEADERS = {"X-Tomato-Internal-Token": "secret", "X-Tomato-Tenant": "1", "X-Request-Id": "req_1"}


class FakePostgres:
    """Answers the few statements ai-service sends. Used as the session factory and as the session."""

    def __init__(self):
        self.down = False
        self.hangs = False
        self.experiment = None
        self.cache = []
        self.traces = []

    def __call__(self):
        return self

    async def __aenter__(self):
        if self.hangs:
            await asyncio.sleep(3600)
        if self.down:
            raise ConnectionRefusedError("postgres is down")
        return self

    async def __aexit__(self, *_):
        return False

    async def commit(self):
        pass

    async def execute(self, statement, params):
        sql, rows = str(statement), []
        if "FROM ab_experiments" in sql:
            rows = [self.experiment] if self.experiment else []
        elif "SELECT response" in sql:
            scores = [(float(np.dot(json.loads(params["vec"]), json.loads(e["vec"]))), e) for e in self.cache
                      if (e["tid"], e["ctx"]) == (params["tid"], params["ctx"])]
            rows = [SimpleNamespace(score=s, response=json.loads(e["resp"])) for s, e in sorted(scores, key=lambda x: -x[0])]
        elif "INSERT INTO cache_entries" in sql:
            self.cache.append(params)
        elif "INSERT INTO request_traces" in sql:
            self.traces.append(params)
        elif "FROM request_traces" in sql:
            rows = [SimpleNamespace(_mapping=t) for t in self.traces if params.get("trc") in (None, t["trc"])]
        return Rows(rows)


class Rows(list):
    @property
    def rowcount(self):
        return len(self)

    def first(self):
        return self[0] if self else None


class Upstream:
    """One provider's HTTP API. Replies are used in order, and the last one stays."""

    def __init__(self, *replies):
        self.replies = list(replies) or [answer()]
        self.requests = []

    def __call__(self, request):
        self.requests.append(json.loads(request.content) if request.content else request.url.path)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def answer(content="Hello!", model="m", tokens=(10, 2), **message):
    return httpx.Response(200, json={
        "id": "c1", "object": "chat.completion", "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content, **message}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]},
    })


def stream(*words, usage=True, done=True):
    events = [{"id": "c1", "model": "m", "choices": [{"index": 0, "delta": {"content": w}}]} for w in words]
    if usage:
        events.append({"id": "c1", "model": "m", "choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": len(words)}})
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + ("data: [DONE]\n\n" if done else "")
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=body)


class Platform:
    def __init__(self, client, rdb, db):
        self.client, self.rdb, self.db = client, rdb, db
        self.upstreams = {}

    def providers(self, **upstreams):
        """Use these providers, in this order. The first one is the default."""
        self.upstreams = upstreams
        providers = {}
        for name, upstream in upstreams.items():
            provider = OpenAIProvider(
                "http://provider/v1", "key", MODEL_PREFIXES.get(name, ()), FALLBACK_MODELS.get(name, ""), TOOL_CALL_FIELDS.get(name),
            )
            provider._client = httpx.AsyncClient(base_url="http://provider/v1", transport=httpx.MockTransport(upstream))
            providers[name] = provider
        self.router = Router(providers, next(iter(providers)), self.rdb, {})
        self.service = CompletionService(self.router, SemanticCache(self.db, self.rdb, 0.6, 3600), self.rdb, self.db, True)
        main.app.state.router, main.app.state.completions = self.router, self.service
        main.app.state.cache, main.app.state.db = self.service._cache, self.db
        return self

    async def ask(self, content="Hi there", headers=None, settle=True, **body):
        body = {"model": "m", "messages": [{"role": "user", "content": content}], **body}
        resp = await self.client.post("/v1/chat/completions", json=body, headers={**HEADERS, **(headers or {})})
        if settle:
            await self.settle()
        return resp

    async def settle(self):
        """Wait for the work that goes on after the response."""
        while self.service._background:
            await asyncio.gather(*self.service._background)

    async def traces(self, tenant=1):
        return [json.loads(fields["data"]) for _, fields in await self.rdb.xrange(f"trace.events:{tenant}")]


@pytest_asyncio.fixture
async def platform(monkeypatch):
    monkeypatch.setattr(completions, "RETRY_429_DEFAULT_WAIT", 0)
    server = FakeServer()
    rdb = FakeAsyncRedis(server=server, decode_responses=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(main.app), base_url="http://ai", headers=HEADERS) as client:
        running = Platform(client, rdb, FakePostgres())
        running.redis_server = server
        yield running.providers(mock=Upstream())
    await rdb.aclose()


@pytest.fixture
def rdb():
    return FakeAsyncRedis(decode_responses=True)
