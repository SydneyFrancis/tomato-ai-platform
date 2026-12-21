from __future__ import annotations

import logging
from typing import Any, AsyncIterator

import httpx

from .base import Provider

log = logging.getLogger(__name__)


class MockProvider(Provider):
    """Forwards to the Go mock-provider for local testing."""

    name = "mock"

    def __init__(self, base_url: str):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Content-Type": "application/json"},
            timeout=httpx.Timeout(connect=5, read=60, write=10, pool=5),
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=100),
        )

    async def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        body = {**body, "stream": False}
        resp = await self._client.post("/v1/chat/completions", json=body)
        resp.raise_for_status()
        return resp.json()

    async def chat_stream(self, body: dict[str, Any]) -> AsyncIterator[bytes]:
        body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        async with self._client.stream("POST", "/v1/chat/completions", json=body) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    yield (line + "\n\n").encode()

    async def close(self) -> None:
        await self._client.aclose()
