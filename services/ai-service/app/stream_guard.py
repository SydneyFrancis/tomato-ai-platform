"""Checks a stream while it runs: removes personal data, and notices harmful text before it is sent."""

from __future__ import annotations

from typing import Any

from . import guardrails, sse


class StreamGuard:
    """Holds back the end of the text, because a phone number may arrive in several pieces."""

    def __init__(self) -> None:
        self._held: dict[int, str] = {}  # by index of the choice
        self._sent: dict[int, str] = {}  # the end of what was passed on
        self._base: dict[str, Any] = {}
        self.harmful = False

    def push(self, chunk: bytes) -> bytes:
        """What can be passed on now. Stop when harmful is set."""
        events = sse.events([chunk])
        if not events:
            return self.rest() + chunk if sse.is_end(chunk) else b""
        for event in events:
            self._base |= {name: event[name] for name in ("id", "object", "created", "model") if name in event}
            for choice in event.get("choices") or []:
                self._check(choice)
        return b"".join(map(sse.event, events))

    def rest(self) -> bytes:
        """The text still held back, for a stream that ends without saying so."""
        held, self._held = self._held, {}
        return b"".join(
            sse.event({**self._base, "choices": [
                {"index": index, "delta": {"content": guardrails.redact_pii(text)}, "finish_reason": None},
            ]})
            for index, text in held.items() if text
        )

    def _check(self, choice: dict[str, Any]) -> None:
        index, delta = choice.get("index", 0), choice.get("delta") or {}
        text = self._held.get(index, "") + (delta.get("content") or "")
        if not text:
            return
        sent = self._sent.get(index, "")
        if guardrails.check_output(sent + text):
            self.harmful = True
            return
        length = len(text) if choice.get("finish_reason") else guardrails.safe_length(text)
        self._held[index] = text[length:]
        self._sent[index] = (sent + text[:length])[-guardrails.LONGEST_MATCH:]
        choice["delta"] = {**delta, "content": guardrails.redact_pii(text[:length])}
