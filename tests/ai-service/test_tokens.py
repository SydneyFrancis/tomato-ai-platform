import pytest
import tiktoken

from app.tokens import count_messages


@pytest.mark.parametrize("model,encoding", [("gpt-4o", "o200k_base"), ("gpt-4", "cl100k_base"), ("qwen2.5:0.5b", "cl100k_base"), ("text-davinci-003", "cl100k_base")])
def test_counts_with_the_models_encoding(model, encoding):
    text = "ग्राहक को refund चाहिए"
    expected = len(tiktoken.get_encoding(encoding).encode(text)) + len(tiktoken.get_encoding(encoding).encode("user")) + 6
    assert count_messages([{"role": "user", "content": text}], model) == expected
    assert count_messages([{"role": "user", "content": [{"type": "text", "text": text}, {"type": "image_url"}]}], model) == expected
