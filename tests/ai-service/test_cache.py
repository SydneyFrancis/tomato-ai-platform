"""The cache must save work without ever serving the answer to another question."""

import json

import numpy as np
import pytest
from conftest import Upstream, answer, stream

from app.cache import CacheKey, _embed
from app.schemas import parse_chat_request

OFFER = ("Write a personalised offer for customer {c}, a {t} member who spent Rs {a} at {m}. "
         "Keep it under 30 words and end with a call to action.")
ASHA = {"c": "Asha", "t": "gold", "a": "1200", "m": "Pizza Hut"}


def key(content, **body):
    return CacheKey.of(parse_chat_request({"model": "m", "messages": [{"role": "user", "content": content}], **body}))


@pytest.mark.parametrize("a,b", [
    *[(OFFER.format(**ASHA), OFFER.format(**{**ASHA, **other})) for other in (
        {"a": "9800"}, {"c": "Ravi"}, {"t": "silver"}, {"m": "Burger King"})],
    ("Where is order 1001?", "Where is order 1002?"),
    ("Can I get a refund?", "Can I not get a refund?"),
    ("Can I get a refund?", "Can't I get a refund?"),
    ("Flights from Delhi to Mumbai", "Flights to Delhi from Mumbai"),
    ("Are you a cardiothoracic surgeon?", "What is a cardiothoracic surgeon?"),
    ("Tell me a joke about engineers", "What is a joke about engineers"),
    ("price of 1.5 kg", "price of 15 kg"),
    ("What is -5 + 3", "What is 5 + 3"),
    ("रवि की उम्र क्या है", "रवि का उम्र क्या है"),
    ("Hi", "Thanks"),
])
def test_different_questions_never_share_an_answer(a, b):
    assert key(a).context_hash != key(b).context_hash


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [
    "what is the refund policy for  damaged goods",
    "Please tell me: what is the refund policy for damaged goods?",
    "Hi, could you tell me what is the refund policy for damaged goods? Thanks!",
    "Explain the refund policy for damaged goods.",
    "Can you tell me about the refund policy for damaged goods, please?",
    "Describe the refund policy for damaged goods",
])
async def test_the_same_question_in_other_words_is_a_hit(platform, again):
    first = await platform.ask("What's the refund policy for damaged goods?")
    second = await platform.ask(again)
    assert first.headers["X-Tomato-Cache"] == "miss" and second.headers["X-Tomato-Cache"] == "hit"
    assert second.json() == first.json() and len(platform.upstreams["mock"].requests) == 1
    trace = (await platform.traces())[-1]
    assert (trace["provider"], trace["cache_hit"], trace["cost_micro"]) == ("cache", True, 0)
    metrics = (await platform.client.get("/cache/metrics")).json()
    assert (metrics["hits"], metrics["misses"], metrics["hit_rate"]) == (1, 1, 0.5)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"headers": {"X-Tomato-Tenant": "2"}}, {"headers": {"X-Tomato-Cache": "off"}}, {"model": "other"}, {"temperature": 0.9},
    {"max_tokens": 5}, {"tools": [{"type": "function", "function": {"name": "f"}}]},
    {"messages": [{"role": "system", "content": "Customer Ravi"}, {"role": "user", "content": "Hi there"}]},
], ids=str)
async def test_what_else_makes_it_another_question(platform, change):
    await platform.ask("Hi there")
    assert (await platform.ask("Hi there", **change)).headers["X-Tomato-Cache"] == "miss"


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed_first", [True, False])
async def test_a_hit_comes_in_the_form_that_was_asked_for(platform, streamed_first):
    call = {"index": 0, "id": "t1", "function": {"name": "find", "arguments": '{"q": 1}'}}
    events = [{"choices": [{"delta": {"tool_calls": [call]}}]}, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}]
    streamed = stream(usage=False, done=False)
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    streamed = type(streamed)(200, headers={"Content-Type": "text/event-stream"}, text=body + "data: [DONE]\n\n")
    whole = answer(None, tool_calls=[{k: v for k, v in call.items() if k != "index"} | {"type": "function"}])
    platform.providers(mock=Upstream(streamed if streamed_first else whole))
    await platform.ask(stream=streamed_first)
    hit = await platform.ask(stream=not streamed_first)
    assert hit.headers["X-Tomato-Cache"] == "hit"
    if streamed_first:
        message = hit.json()["choices"][0]["message"]
    else:
        assert hit.headers["content-type"].startswith("text/event-stream") and hit.text.endswith("data: [DONE]\n\n")
        message = json.loads(hit.text.split("\n\n")[0][6:])["choices"][0]["delta"]
    assert message["tool_calls"][0]["function"] == {"name": "find", "arguments": '{"q": 1}'}


def test_only_text_is_cached():
    assert key([{"type": "image_url"}]) is None and key("  ") is None
    assert CacheKey.of(parse_chat_request({"model": "m", "messages": []})) is None


def test_embedding():
    a, b = _embed("what is the capital of france"), _embed("how to cook pasta with tomato sauce")
    assert abs(np.linalg.norm(a) - 1) < 1e-5 and float(a @ b) < 0.5 and not _embed("").any()
