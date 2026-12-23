from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, AsyncIterator


class Provider(ABC):
    name: str

    @abstractmethod
    async def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """Non-streaming completion. Returns the full response dict."""

    @abstractmethod
    async def chat_stream(self, body: dict[str, Any]) -> AsyncIterator[bytes]:
        """Streaming completion. Yields raw SSE lines (b'data: {...}\\n\\n')."""

    @abstractmethod
    async def close(self) -> None:
        ...
