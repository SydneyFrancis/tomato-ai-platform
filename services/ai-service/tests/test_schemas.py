from app.schemas import build_provider_body, cache_key, parse_chat_request


def test_parse_basic():
    body = {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}
    req = parse_chat_request(body)
    assert req["model"] == "gpt-4o"
    assert req["stream"] is False
    assert len(req["messages"]) == 1


def test_cache_key_normalized():
    msgs = [{"role": "user", "content": "Hello World"}]
    k1 = cache_key("gpt-4o", msgs)
    msgs2 = [{"role": "user", "content": "  hello   world  "}]
    k2 = cache_key("gpt-4o", msgs2)
    assert k1 == k2


def test_cache_key_different_model():
    msgs = [{"role": "user", "content": "hi"}]
    k1 = cache_key("gpt-4o", msgs)
    k2 = cache_key("gemini-pro", msgs)
    assert k1 != k2


def test_build_provider_body_caps_tokens():
    req = {
        "model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}],
        "stream": False, "max_tokens": 1000,
        "tools": None, "tool_choice": None, "temperature": None,
        "top_p": None, "n": None, "stop": None,
    }
    body = build_provider_body(req, budget_remaining=500)
    assert body["max_tokens"] == 500


def test_build_provider_body_no_budget():
    req = {
        "model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}],
        "stream": False, "max_tokens": 1000,
        "tools": None, "tool_choice": None, "temperature": None,
        "top_p": None, "n": None, "stop": None,
    }
    body = build_provider_body(req, budget_remaining=None)
    assert body["max_tokens"] == 1000
