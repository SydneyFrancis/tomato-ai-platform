from __future__ import annotations

import logging
from typing import Any, AsyncIterator

import httpx

from .base import Provider

log = logging.getLogger(__name__)

DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=httpx.Timeout(connect=5, read=120, write=10, pool=5),
        )

    async def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        body = {**body, "stream": False}
        resp = await self._client.post("/chat/completions", json=body)
        resp.raise_for_status()
        return resp.json()

    async def chat_stream(self, body: dict[str, Any]) -> AsyncIterator[bytes]:
        body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        async with self._client.stream("POST", "/chat/completions", json=body) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    yield (line + "\n\n").encode()

    async def close(self) -> None:
        await self._client.aclose()
