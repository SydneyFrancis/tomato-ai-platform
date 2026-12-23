from __future__ import annotations

import hashlib
import json
import re
from typing import Any


def parse_chat_request(body: dict[str, Any]) -> dict[str, Any]:
    response_format = body.get("response_format")
    json_schema = None
    if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
        schema_obj = response_format.get("json_schema", {})
        json_schema = schema_obj.get("schema") if isinstance(schema_obj, dict) else None

    return {
        "model": body.get("model", ""),
        "messages": body.get("messages", []),
        "stream": body.get("stream", False),
        "stream_options": body.get("stream_options"),
        "tools": body.get("tools"),
        "tool_choice": body.get("tool_choice"),
        "max_tokens": body.get("max_tokens"),
        "temperature": body.get("temperature"),
        "top_p": body.get("top_p"),
        "n": body.get("n"),
        "stop": body.get("stop"),
        "response_format": response_format,
        "json_schema": json_schema,
    }


_WHITESPACE = re.compile(r"\s+")


def cache_key(model: str, messages: list[dict]) -> str:
    normalized = []
    for m in messages:
        role = m.get("role", "")
        content = m.get("content", "")
        if isinstance(content, str):
            content = _WHITESPACE.sub(" ", content.lower().strip())
        normalized.append({"role": role, "content": content})
    blob = json.dumps({"model": model, "messages": normalized}, sort_keys=True)
    return "cache:" + hashlib.sha256(blob.encode()).hexdigest()[:32]


def build_provider_body(req: dict[str, Any], budget_remaining: int | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": req["model"],
        "messages": req["messages"],
        "stream": req["stream"],
    }
    if req["stream"]:
        body["stream_options"] = {"include_usage": True}

    max_tokens = req.get("max_tokens")
    if budget_remaining is not None and budget_remaining > 0:
        cap = budget_remaining
        if max_tokens is not None:
            cap = min(max_tokens, budget_remaining)
        body["max_tokens"] = cap
    elif max_tokens is not None:
        body["max_tokens"] = max_tokens

    for key in ("tools", "tool_choice", "temperature", "top_p", "n", "stop", "response_format"):
        if req.get(key) is not None:
            body[key] = req[key]

    return body
