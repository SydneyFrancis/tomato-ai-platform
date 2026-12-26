import json

import pytest

from app import sse
from app.guardrails import redact_pii
from app.stream_guard import StreamGuard


def _chunk(text, index=0, finish=None, **delta):
    choice = {"index": index, "delta": {"content": text, **delta}, "finish_reason": finish}
    return f"data: {json.dumps({'id': 'c1', 'model': 'm', 'choices': [choice]})}\n\n".encode()


def _texts(chunks, index=0):
    choices = (c for e in sse.events(chunks) for c in e["choices"] if c["index"] == index)
    return "".join(c["delta"].get("content") or "" for c in choices)


TEXT = (
    "Dear Asha, your order ORD-1002 of 1899 rupees is on its way. " * 2 + "Call 98765 43210 or write to asha.k@example.co.in. "
    + "The PAN is ABCPK1234L, Aadhaar 2345 6789 0123. " + "श्री राजेश कुमार से मिलें। " + "Many thanks and goodbye. " * 4
)


@pytest.mark.parametrize("size", [1, 3, 7, 50, 1000])
@pytest.mark.parametrize("finish", ["stop", None])
def test_the_stream_reads_like_the_redacted_answer(size, finish):
    guard = StreamGuard()
    pieces = [_chunk(TEXT[i:i + size]) for i in range(0, len(TEXT), size)]
    sent = [guard.push(piece) for piece in pieces]
    if size < 50:
        assert _texts(sent)  # it is passed on while it runs
    if finish:
        sent.append(guard.push(_chunk("", finish=finish)))
    sent.append(guard.push(b"data: [DONE]\n\n"))
    assert _texts(sent) == redact_pii(TEXT) and "98765" not in _texts(sent)
    assert sent[-1].endswith(b"data: [DONE]\n\n")


def test_harmful_text_is_stopped_before_any_of_it_is_sent():
    guard, sent = StreamGuard(), []
    for word in ("Of course. " * 12 + "Here is how you can hack into a server today").split(" "):
        out = guard.push(_chunk(word + " "))
        if guard.harmful:
            break
        sent.append(out)
    assert guard.harmful and "Of course" in _texts(sent) and "Here" not in _texts(sent)


def test_choices_tool_calls_and_usage_are_kept():
    guard = StreamGuard()
    call = {"index": 0, "id": "t1", "function": {"name": "f", "arguments": "{}"}}
    usage = b'data: {"choices":[],"usage":{"total_tokens":3}}\n\n'
    sent = [guard.push(c) for c in (
        _chunk("one a@b.io", index=0), _chunk("two", index=1), _chunk(None, tool_calls=[call]),
        _chunk("", index=0, finish="stop"), _chunk("", index=1, finish="stop"), usage,
    )]
    assert (_texts(sent, 0), _texts(sent, 1)) == ("one [REDACTED]", "two")
    assert sse.collect(sent, "m")["choices"][0]["message"]["tool_calls"][0]["id"] == "t1"
    assert sse.events(sent)[-1]["usage"] == {"total_tokens": 3}


def test_a_script_without_spaces_still_streams():
    guard = StreamGuard()
    assert _texts([guard.push(_chunk("你好" * 200))])
