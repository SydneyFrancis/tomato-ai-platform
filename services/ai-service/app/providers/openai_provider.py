"""Client for any provider with an OpenAI-compatible API.

OpenAI, Gemini, Groq, llama.cpp and the mock provider differ only in address, key and models.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx

CHAT_PATH = "/chat/completions"
MODELS_PATH = "/models"
TIMEOUT = httpx.Timeout(connect=5, read=120, write=10, pool=5)
LIMITS = httpx.Limits(max_connections=200, max_keepalive_connections=100)


class OpenAIProvider:
    def __init__(
        self, base_url: str, api_key: str, models: tuple[str, ...] = (), default_model: str = "",
        tool_call_fields: dict[str, Any] | None = None,
    ):
        """With a default_model, a name that starts with none of models is replaced by it.

        tool_call_fields are what this provider wants to see in earlier tool calls.
        """
        self._models = models
        self._default_model = default_model
        self._tool_call_fields = tool_call_fields or {}
        self._client = httpx.AsyncClient(
            base_url=base_url, headers={"Authorization": f"Bearer {api_key}"}, timeout=TIMEOUT, limits=LIMITS,
        )

    def _prepare(self, body: dict[str, Any]) -> dict[str, Any]:
        """The request as this provider accepts it."""
        if self._default_model and not body["model"].lower().startswith(self._models):
            body = {**body, "model": self._default_model}
        if self._tool_call_fields:
            body = {**body, "messages": [self._with_tool_call_fields(m) for m in body["messages"]]}
        return body

    def _with_tool_call_fields(self, message: dict[str, Any]) -> dict[str, Any]:
        calls = message.get("tool_calls") or []
        if not calls or any(call.keys() & self._tool_call_fields.keys() for call in calls):
            return message
        return {**message, "tool_calls": [{**call, **self._tool_call_fields} for call in calls]}

    async def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """Non-streaming completion. Returns the full response dict."""
        resp = await self._client.post(CHAT_PATH, json={**self._prepare(body), "stream": False})
        resp.raise_for_status()
        return resp.json()

    async def chat_stream(self, body: dict[str, Any]) -> AsyncIterator[bytes]:
        """Streaming completion. Yields raw SSE lines (b'data: {...}\\n\\n')."""
        body = {**self._prepare(body), "stream": True, "stream_options": {"include_usage": True}}
        async with self._client.stream("POST", CHAT_PATH, json=body) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    yield (line + "\n\n").encode()

    async def ping(self) -> None:
        """Raise unless the provider answers. Listing models costs no tokens."""
        (await self._client.get(MODELS_PATH)).raise_for_status()

    async def close(self) -> None:
        await self._client.aclose()
