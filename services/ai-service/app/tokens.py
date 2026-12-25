"""Model-aware token counting using tiktoken.

After the gateway admits a request (key, RPM, gross budget gate), this module
does the exact count so the AI service can reject requests that would exceed
the team's remaining token budget and cap max_tokens precisely.
"""

from __future__ import annotations

import logging

import tiktoken

log = logging.getLogger(__name__)

_DEFAULT_ENCODING = "cl100k_base"

_cache: dict[str, tiktoken.Encoding] = {}


def _enc(model: str) -> tiktoken.Encoding:
    if model not in _cache:
        try:
            _cache[model] = tiktoken.encoding_for_model(model)
        except KeyError:
            _cache[model] = tiktoken.get_encoding(_DEFAULT_ENCODING)
    return _cache[model]


def count_messages(messages: list[dict], model: str) -> int:
    enc = _enc(model)
    total = 0
    for msg in messages:
        total += 4
        for key, val in msg.items():
            if isinstance(val, str):
                total += len(enc.encode(val))
            elif isinstance(val, list):
                for part in val:
                    if isinstance(part, dict):
                        text = part.get("text", "")
                        if isinstance(text, str):
                            total += len(enc.encode(text))
    total += 2
    return total
