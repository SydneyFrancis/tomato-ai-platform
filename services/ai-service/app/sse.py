"""Server-sent events: turn a finished stream into one answer, and a cached answer back into a stream."""

from __future__ import annotations

from typing import Any

import orjson

MEDIA_TYPE = "text/event-stream"
DATA = "data:"
DONE = "[DONE]"


def events(chunks: list[bytes]) -> list[dict[str, Any]]:
    """The JSON events in these chunks."""
    found = []
    for line in b"".join(chunks).decode("utf-8", errors="replace").splitlines():
        payload = line.removeprefix(DATA).strip()
        if line.startswith(DATA) and payload != DONE:
            try:
                found.append(orjson.loads(payload))
            except orjson.JSONDecodeError:
                continue
    return found


def collect(chunks: list[bytes], model: str) -> dict[str, Any]:
    """The chat.completion that the stream adds up to."""
    answer: dict[str, Any] = {"object": "chat.completion", "model": model}
    content, finish_reason, tool_calls = [], None, {}
    for found in events(chunks):
        answer |= {name: found[name] for name in ("id", "created", "model", "usage") if found.get(name)}
        for choice in (found.get("choices") or [])[:1]:
            delta = choice.get("delta") or {}
            content.append(delta.get("content") or "")
            finish_reason = choice.get("finish_reason") or finish_reason
            for part in delta.get("tool_calls") or []:
                _add_tool_call(tool_calls, part)
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content)}
    if tool_calls:
        message |= {"content": message["content"] or None, "tool_calls": [tool_calls[i] for i in sorted(tool_calls)]}
    usage = answer.get("usage") or {}
    text = "".join(content)
    if text and not usage.get("completion_tokens"):  # the stream ended before the provider sent its count
        estimated = (len(text) + 3) // 4
        answer["usage"] = {**usage, "completion_tokens": estimated, "total_tokens": usage.get("prompt_tokens", 0) + estimated}
    return {**answer, "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}]}


def _add_tool_call(tool_calls: dict[int, dict], part: dict) -> None:
    """The name comes in the first piece of a tool call, its arguments spread over the next ones."""
    call = tool_calls.setdefault(part.get("index", 0), {"type": "function", "function": {"name": "", "arguments": ""}})
    if part.get("id"):
        call["id"] = part["id"]
    function = part.get("function") or {}
    call["function"]["name"] += function.get("name") or ""
    call["function"]["arguments"] += function.get("arguments") or ""


def replay(answer: dict[str, Any]) -> list[bytes]:
    """The answer as a stream: the whole message in one chunk, then the end, the usage and [DONE]."""
    base = {name: answer[name] for name in ("id", "created", "model") if name in answer}
    base["object"] = "chat.completion.chunk"
    choice = answer["choices"][0]
    delta = dict(choice["message"])
    if delta.get("tool_calls"):
        delta["tool_calls"] = [{"index": i, **call} for i, call in enumerate(delta["tool_calls"])]
    parts = [
        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": choice.get("finish_reason") or "stop"}]},
    ]
    if answer.get("usage"):
        parts.append({**base, "choices": [], "usage": answer["usage"]})
    return [event(part) for part in parts] + [_line(DONE.encode())]


def encode(*last: dict[str, Any]) -> bytes:
    """The last events of a stream, and its end."""
    return b"".join(map(event, last)) + _line(DONE.encode())


def event(data: dict[str, Any]) -> bytes:
    return _line(orjson.dumps(data))


def is_end(chunk: bytes) -> bool:
    return DONE.encode() in chunk


def _line(payload: bytes) -> bytes:
    return f"{DATA} ".encode() + payload + b"\n\n"
