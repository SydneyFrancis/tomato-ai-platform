from __future__ import annotations

from typing import Any, AsyncIterator

from ..config import OLLAMA_MODELS
from .openai_provider import OpenAIProvider


class OllamaProvider(OpenAIProvider):
    """Ollama via its OpenAI-compatible /v1 endpoint, with model mapping."""

    name = "ollama"

    def __init__(self, base_url: str, default_model: str = "qwen2.5:0.5b"):
        super().__init__(api_key="ollama", base_url=base_url)
        self._default_model = default_model

    def _map(self, body: dict[str, Any]) -> dict[str, Any]:
        body = dict(body)
        model = body.get("model", "")
        if any(model.lower().startswith(m) for m in OLLAMA_MODELS):
            pass
        else:
            body["model"] = self._default_model
        body.pop("stream_options", None)
        return body

    async def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        return await super().chat(self._map(body))

    async def chat_stream(self, body: dict[str, Any]) -> AsyncIterator[bytes]:
        async for chunk in super().chat_stream(self._map(body)):
            yield chunk
