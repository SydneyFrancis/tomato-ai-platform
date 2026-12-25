from app.schemas import build_provider_body, parse_chat_request


def test_parse_basic():
    body = {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}
    req = parse_chat_request(body)
    assert req["model"] == "gpt-4o"
    assert req["stream"] is False
    assert len(req["messages"]) == 1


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
