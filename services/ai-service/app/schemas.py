from __future__ import annotations

from typing import Any

# Sent to the provider unchanged when the client set them.
PASSTHROUGH_FIELDS = ("tools", "tool_choice", "temperature", "top_p", "n", "stop", "response_format")
# The longest answer when the client sets no limit. Groq refuses a request that asks for more.
MAX_ANSWER_TOKENS = 16_384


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
        "max_tokens": body.get("max_tokens"),
        "json_schema": json_schema,
        **{field: body.get(field) for field in PASSTHROUGH_FIELDS},
    }


class BudgetExceeded(Exception):
    pass


def build_provider_body(
    req: dict[str, Any], budget_remaining: int | None, budget_policy: str = "soft",
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": req["model"],
        "messages": req["messages"],
        "stream": req["stream"],
    }
    if req["stream"]:
        body["stream_options"] = {"include_usage": True}

    max_tokens = req.get("max_tokens")
    if budget_remaining is not None and budget_remaining > 0:
        wanted = max_tokens if max_tokens is not None else min(budget_remaining, MAX_ANSWER_TOKENS)
        if budget_policy == "hard" and wanted > budget_remaining:
            raise BudgetExceeded(
                f"Requested max_tokens ({wanted}) exceeds remaining budget ({budget_remaining}). "
                "Set budget_policy to 'soft' for automatic capping."
            )
        body["max_tokens"] = min(wanted, budget_remaining)
    elif max_tokens is not None:
        body["max_tokens"] = max_tokens

    for field in PASSTHROUGH_FIELDS:
        if req.get(field) is not None:
            body[field] = req[field]

    return body
