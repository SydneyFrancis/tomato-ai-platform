"""Model-aware token counting using tiktoken.

After the gateway admits a request (key, RPM, gross budget gate), this module
does the exact count so the AI service can reject requests that would exceed
the team's remaining token budget and cap max_tokens precisely.
"""

from __future__ import annotations

import tiktoken

DEFAULT_ENCODING = "cl100k_base"
# Loaded once, at startup. The Dockerfile stores the files in the image, so no request waits for a download.
ENCODINGS = {name: tiktoken.get_encoding(name) for name in (DEFAULT_ENCODING, "o200k_base")}


def _encoding_of(model: str) -> tiktoken.Encoding:
    try:
        name = tiktoken.encoding_name_for_model(model)
    except KeyError:
        name = DEFAULT_ENCODING
    return ENCODINGS.get(name, ENCODINGS[DEFAULT_ENCODING])


def cut(text: str, model: str, limit: int) -> str:
    """The first limit tokens of the text."""
    enc = _encoding_of(model)
    tokens = enc.encode(text, disallowed_special=())
    # A cut inside a character leaves a replacement character behind.
    return text if len(tokens) <= limit else enc.decode(tokens[:limit]).rstrip("\ufffd")


def count_messages(messages: list[dict], model: str) -> int:
    enc = _encoding_of(model)
    total = 0
    for msg in messages:
        total += 4
        for val in msg.values():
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
