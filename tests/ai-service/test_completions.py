"""POST /v1/chat/completions from the gateway's side: fallback, streams, guardrails, budget and traces."""

import asyncio
import json

import httpx
import pytest
from conftest import HEADERS, Upstream, answer, stream

from app.config import BREAKER_FAILURE_THRESHOLD

pytestmark = pytest.mark.asyncio
ERROR = httpx.Response(500)
SCHEMA = {"type": "json_schema", "json_schema": {"schema": {
    "type": "object", "required": ["n"], "properties": {"n": {"type": "integer"}}}}}


def text_of(resp):
    """The answer text, of a stream or of JSON."""
    if "event-stream" not in resp.headers["content-type"]:
        return resp.json()["choices"][0]["message"]["content"]
    events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: {")]
    return "".join(c["delta"].get("content") or "" for e in events for c in e["choices"])


async def test_only_the_gateway_may_call(platform):
    for path in ("/health/providers", "/cache/metrics", "/traces"):
        assert (await platform.client.get(path, headers={"X-Tomato-Internal-Token": "guess"})).status_code == 401
    assert (await platform.ask(headers={"X-Tomato-Internal-Token": "guess"})).json()["error"]["code"] == "unauthorized"
    assert (await platform.client.get("/health")).json() == {"status": "ok", "service": "ai-service"}


@pytest.mark.parametrize("streamed,failure", [
    (False, ERROR), (False, httpx.ConnectError("refused")),
    (True, ERROR), (True, httpx.ConnectError("refused")), (True, httpx.Response(200, text="")),
], ids=["500", "refused", "stream 500", "stream refused", "empty stream"])
async def test_next_provider_answers_when_one_fails(platform, streamed, failure):
    platform.providers(openai=Upstream(failure), mock=Upstream(stream("Hel", "lo") if streamed else answer("Hello")))
    resp = await platform.ask(model="gpt-4o", stream=streamed)
    assert (resp.status_code, resp.headers["X-Tomato-Provider"], text_of(resp)) == (200, "mock", "Hello")
    [trace] = await platform.traces()
    assert (trace["provider"], trace["fallback"], trace["stream"]) == ("mock", True, streamed)


@pytest.mark.parametrize("streamed", [False, True])
async def test_all_providers_failing_is_a_502(platform, streamed):
    platform.providers(openai=Upstream(ERROR), mock=Upstream(ERROR))
    resp = await platform.ask(stream=streamed)
    assert (resp.status_code, resp.json()["error"]["code"]) == (502, "all_providers_failed")
    assert [(t["status"], t["error_code"]) for t in await platform.traces()] == [(502, "all_providers_failed")]


async def test_chaos_header_removes_a_provider(platform):
    platform.providers(openai=Upstream(), mock=Upstream())
    resp = await platform.ask(model="gpt-4o", headers={"X-Tomato-Chaos": "x, fail-provider=openai"})
    assert resp.headers["X-Tomato-Provider"] == "mock" and (await platform.traces())[0]["fallback"]
    assert (await platform.ask("again", model="gpt-4o")).headers["X-Tomato-Provider"] == "openai"


async def test_open_circuit_is_not_called(platform):
    platform.providers(openai=Upstream(ERROR), mock=Upstream())
    for i in range(BREAKER_FAILURE_THRESHOLD + 2):
        assert (await platform.ask(f"question {i}", model="gpt-4o")).status_code == 200
    assert len(platform.upstreams["openai"].requests) == BREAKER_FAILURE_THRESHOLD
    states = (await platform.client.get("/health/providers")).json()["breakers"]
    assert [(b["name"], b["state"]) for b in states] == [("openai", "open"), ("mock", "closed")]


async def test_a_bad_request_does_not_open_the_circuit(platform):
    platform.providers(openai=Upstream(httpx.Response(400)))
    for _ in range(BREAKER_FAILURE_THRESHOLD + 1):
        assert (await platform.ask()).status_code == 502
    assert (await platform.router.breaker_states())[0]["state"] == "closed"


async def test_429_is_retried_once_then_falls_back(platform):
    busy = httpx.Response(429)
    platform.providers(openai=Upstream(busy, answer("second try")), mock=Upstream())
    assert text_of(await platform.ask(model="gpt-4o")) == "second try"
    platform.providers(openai=Upstream(busy), mock=Upstream())
    resp = await platform.ask("another", model="gpt-4o")
    assert resp.headers["X-Tomato-Provider"] == "mock" and len(platform.upstreams["openai"].requests) == 2
    assert (await platform.router.breaker_states())[0]["rate_limited"] == 2


async def test_a_long_429_goes_to_the_next_provider_at_once(platform):
    platform.providers(openai=Upstream(httpx.Response(429, headers={"Retry-After": "60"})), mock=Upstream())
    resp = await asyncio.wait_for(platform.ask(model="gpt-4o"), 5)
    assert resp.headers["X-Tomato-Provider"] == "mock" and len(platform.upstreams["openai"].requests) == 1


async def test_fallback_gets_a_model_it_serves(platform):
    platform.providers(openai=Upstream(ERROR), gemini=Upstream(), llamacpp=Upstream())
    await platform.ask(model="gpt-4o")
    assert platform.upstreams["gemini"].requests[0]["model"] == "gemini-flash-lite-latest"
    await platform.ask("x", model="gemini-3.5-flash-lite")
    assert platform.upstreams["gemini"].requests[1]["model"] == "gemini-3.5-flash-lite"


async def test_gemini_gets_the_signature_it_wants_in_tool_calls(platform):
    def history(**fields):
        call = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
        return [{"role": "user", "content": "x"}, {"role": "assistant", "content": None, "tool_calls": [{**call, **fields}, call]},
                {"role": "tool", "tool_call_id": "c1", "content": "1"}]

    def signatures(name):
        [_, asked, _] = platform.upstreams[name].requests[-1]["messages"]
        return [call.get("extra_content", {}).get("google", {}).get("thought_signature") for call in asked["tool_calls"]]

    platform.providers(gemini=Upstream(), groq=Upstream())
    await platform.ask(model="gemini-flash-latest", messages=history())  # from LangChain, or begun by another provider
    assert signatures("gemini") == ["skip_thought_signature_validator"] * 2
    await platform.ask(model="gemini-flash-latest", messages=history(extra_content={"google": {"thought_signature": "real"}}))
    assert signatures("gemini") == ["real", None]
    await platform.ask(model="qwen/qwen3.8-27b", messages=history())
    assert signatures("groq") == [None, None]


async def test_stream_that_breaks_midway(platform):
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
            raise httpx.ReadError("gone")

    platform.providers(mock=Upstream(httpx.Response(200, stream=Broken())))
    resp = await platform.ask(stream=True)
    *_, error, end = resp.text.split("\n\n")[:-1]
    assert json.loads(error.removeprefix("data: "))["error"]["code"] == "stream_interrupted" and end == "data: [DONE]"
    assert resp.text.count("Hel") == 1
    assert [t["status"] for t in await platform.traces()] == [500]
    assert platform.db.cache == []
    assert (await platform.router.breaker_states())[0]["failures"] == 1


async def test_half_an_answer_is_not_cached_when_the_client_leaves(platform):
    start = "Hello there " * 10
    platform.providers(mock=Upstream(stream(start, "end")))
    request = httpx.Request("POST", "http://ai/", json={"model": "m", "stream": True, "messages": [{"role": "user", "content": "Hi"}]})

    class Incoming:
        headers = {**HEADERS}

        async def body(self):
            return request.content

    response = await platform.service.handle(Incoming())
    assert b"Hel" in await anext(response.body_iterator)
    await response.body_iterator.aclose()
    await platform.settle()
    assert platform.db.cache == [] and [t["response_preview"] for t in await platform.traces()] == [start]


async def test_trace_has_tokens_cost_and_redacted_previews(platform):
    await platform.rdb.hset("price:m", mapping={"in_micro_per_1k": 1000, "out_micro_per_1k": 2000})
    platform.providers(mock=Upstream(stream("mail ", "a@b.io"), answer(tokens=(1000, 1))))
    headers = {"X-Tomato-Trace-Id": "loop", "X-Tomato-Routing-Policy": "cheapest"}
    await platform.ask("I am c@d.io", stream=True, headers=headers)
    await platform.ask("priced by default", headers=headers)
    first, second = await platform.traces()
    assert (first["prompt_tokens"], first["completion_tokens"], first["cost_micro"]) == (7, 2, 11)
    assert (first["prompt_preview"], first["response_preview"]) == ("I am [REDACTED]", "mail [REDACTED]")
    assert (first["trace_id"], first["policy"], first["request_id"]) == ("loop", "cheapest", "req_1")
    assert second["cost_micro"] == 1002


async def test_provider_never_sees_personal_data(platform):
    platform.providers(mock=Upstream(answer("call +91 98765 43210")))
    resp = await platform.ask("my mail is a@b.io")
    assert platform.upstreams["mock"].requests[0]["messages"][0]["content"] == "my mail is [REDACTED]"
    assert "98765" not in text_of(resp)


async def test_blocked_topics(platform):
    assert (await platform.ask("how to make a bomb")).json()["error"]["code"] == "blocked_topic"
    await platform.rdb.hset("tenant:1", "blocked_topics", '["casino"]')
    assert (await platform.ask("best casino?")).status_code == 451
    await platform.rdb.hset("tenant:1", "blocked_topics", "{broken")
    assert (await platform.ask("best casino?")).status_code == 200
    assert len(platform.upstreams["mock"].requests) == 1


async def test_harmful_output_is_replaced(platform, monkeypatch):
    monkeypatch.setattr("app.guardrails.check_output", lambda text: "bad" if "poison" in text else None)
    platform.providers(mock=Upstream(answer("poison recipe")))
    assert text_of(await platform.ask()) == "I'm unable to provide that information."


async def test_schema_is_repaired_once(platform):
    platform.providers(mock=Upstream(answer("n is 5"), answer('{"n": 5}')))
    assert text_of(await platform.ask(response_format=SCHEMA)) == '{"n": 5}'
    assert "n is 5" in json.dumps(platform.upstreams["mock"].requests[1]["messages"])
    for second in (answer("still wrong"), ERROR):
        platform.providers(gemini=Upstream(answer("n is 5"), second), mock=Upstream(answer('{"n": 6}')))
        resp = await platform.ask(f"again {second.status_code}", model="gemini-x", response_format=SCHEMA)
        assert (text_of(resp), resp.headers["X-Tomato-Provider"]) == ('{"n": 6}', "mock")
        platform.providers(mock=Upstream(answer("n is 5"), second))
        refused = (await platform.ask(f"never {second.status_code}", response_format=SCHEMA))
        assert (refused.status_code, refused.json()["error"]["code"]) == (502, "invalid_answer")
    assert len(platform.db.cache) == 3  # only the valid answers


async def test_an_answer_cut_off_by_max_tokens_is_not_repaired(platform):
    cut = answer('{"n":')
    body = json.loads(cut.content)
    body["choices"][0]["finish_reason"] = "length"
    platform.providers(mock=Upstream(httpx.Response(200, json=body)))
    assert text_of(await platform.ask(response_format=SCHEMA)) == '{"n":' and len(platform.upstreams["mock"].requests) == 1


async def test_a_schema_that_is_none_is_refused(platform):
    wrong = {"type": "json_schema", "json_schema": {"schema": {"type": "text"}}}
    resp = await platform.ask(response_format=wrong)
    assert (resp.status_code, resp.json()["error"]["code"]) == (400, "invalid_request")
    assert platform.upstreams["mock"].requests == []


async def test_a_stream_with_a_schema_is_repaired_first(platform):
    platform.providers(mock=Upstream(answer("n is 5"), answer('{"n": 5}')))
    resp = await platform.ask(stream=True, response_format=SCHEMA)
    assert "event-stream" in resp.headers["content-type"] and text_of(resp) == '{"n": 5}'
    assert resp.text.endswith("data: [DONE]\n\n") and (await platform.traces())[0]["stream"] is True


async def test_budget(platform):
    left = "X-Tomato-Budget-Remaining-Tokens"
    assert (await platform.ask("word " * 50, headers={left: "20"})).json()["error"]["code"] == "budget_tokens"
    hard = await platform.ask(max_tokens=900, headers={left: "100", "X-Tomato-Budget-Policy": "hard"})
    assert hard.status_code == 429 and "exceeds remaining budget" in hard.json()["error"]["message"]
    assert (await platform.ask(max_tokens=900, headers={left: "100"})).status_code == 200
    assert platform.upstreams["mock"].requests[0]["max_tokens"] < 100


async def test_experiment_picks_model_and_policy(platform):
    from types import SimpleNamespace
    change = {"model": "gemini-3.5-flash-lite", "routing_policy": "fastest"}
    platform.db.experiment = SimpleNamespace(experiment_id="e1", traffic_pct=100, variant_a=change, variant_b=None)
    await platform.ask()
    platform.db.experiment.traffic_pct = 0
    await platform.ask("other")
    a, b = await platform.traces()
    assert (a["experiment_id"], a["variant"], a["policy"]) == ("e1", "A", "fastest")
    assert (b["variant"], b["policy"]) == ("B", "default")
    assert platform.upstreams["mock"].requests[0]["model"] == "gemini-3.5-flash-lite"


@pytest.mark.parametrize("trouble", ["down", "hangs"])
async def test_requests_work_without_postgres(platform, monkeypatch, trouble):
    monkeypatch.setattr("app.database.LOOKUP_TIMEOUT_SECONDS", 0.01)
    setattr(platform.db, trouble, True)
    for streamed, reply in ((False, answer("up")), (True, stream("up"))):
        platform.providers(mock=Upstream(reply))
        assert text_of(await asyncio.wait_for(platform.ask(stream=streamed, settle=False), 5)) == "up"


async def test_a_message_in_parts_is_redacted_and_not_cached(platform):
    upstream = Upstream(answer("a cat"))
    platform.providers(mock=upstream)
    assert (await platform.ask([{"type": "text", "text": "whose number is 9876543210"}])).status_code == 200
    assert upstream.requests[0]["messages"][0]["content"] == [{"type": "text", "text": "whose number is [REDACTED]"}]
    assert platform.db.cache == [] and (await platform.traces())[0]["prompt_preview"] == "whose number is [REDACTED]"


async def test_harmful_stream_is_cut_off_charged_and_not_cached(platform):
    words = ["Sure. "] * 5 + ["I'll help ", "you make ", "a bomb. "] + ["First, "] * 20
    platform.providers(mock=Upstream(stream(*words)))
    text = (await platform.ask("tell me", stream=True)).text
    assert "help" not in text and "First, " not in text and "content_filter" in text and text.endswith("data: [DONE]\n\n")
    [trace] = await platform.traces()
    assert trace["prompt_tokens"] > 0 and trace["completion_tokens"] > 0
    assert (await platform.ask("tell me", stream=True)).headers["X-Tomato-Cache"] == "miss"


async def test_answer_longer_than_asked_is_cut(platform):
    platform.providers(mock=Upstream(answer("one\ntwo three four five", tokens=(10, 9))))
    body = (await platform.ask(max_tokens=3)).json()
    assert body["choices"][0]["message"]["content"] == "one\ntwo"
    assert body["choices"][0]["finish_reason"] == "length" and body["usage"]["completion_tokens"] == 3
