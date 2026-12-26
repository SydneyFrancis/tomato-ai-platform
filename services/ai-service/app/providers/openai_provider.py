"""Client for any provider with an OpenAI-compatible API.

OpenAI, Gemini, Groq, llama.cpp, Ollama and the mock provider differ only in address, key and models.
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
    def __init__(self, base_url: str, api_key: str, models: tuple[str, ...] = (), default_model: str = ""):
        """With a default_model, a name that starts with none of models is replaced by it."""
        self._models = models
        self._default_model = default_model
        self._client = httpx.AsyncClient(
            base_url=base_url, headers={"Authorization": f"Bearer {api_key}"}, timeout=TIMEOUT, limits=LIMITS,
        )

    def _with_known_model(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self._default_model or body["model"].lower().startswith(self._models):
            return body
        return {**body, "model": self._default_model}

    async def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """Non-streaming completion. Returns the full response dict."""
        resp = await self._client.post(CHAT_PATH, json={**self._with_known_model(body), "stream": False})
        resp.raise_for_status()
        return resp.json()

    async def chat_stream(self, body: dict[str, Any]) -> AsyncIterator[bytes]:
        """Streaming completion. Yields raw SSE lines (b'data: {...}\\n\\n')."""
        body = {**self._with_known_model(body), "stream": True, "stream_options": {"include_usage": True}}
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
