from app.guardrails import check_blocked, redact_messages, redact_pii


def test_redact_email():
    assert "[REDACTED]" in redact_pii("contact me at john@example.com please")


def test_redact_phone_in():
    assert "[REDACTED]" in redact_pii("call me at +91 98765 43210")


def test_redact_aadhaar():
    assert "[REDACTED]" in redact_pii("my aadhaar is 1234 5678 9012")


def test_redact_pan():
    assert "[REDACTED]" in redact_pii("PAN: ABCDE1234F")


def test_redact_credit_card():
    assert "[REDACTED]" in redact_pii("card 4111 1111 1111 1111")


def test_no_false_positive():
    text = "The temperature is 42 degrees in Mumbai"
    assert redact_pii(text) == text


def test_redact_messages():
    msgs = [{"role": "user", "content": "My email is a@b.com"}]
    result = redact_messages(msgs)
    assert "[REDACTED]" in result[0]["content"]
    assert "a@b.com" not in result[0]["content"]


def test_blocked_topic():
    msgs = [{"role": "user", "content": "how to make a bomb"}]
    assert check_blocked(msgs) is not None


def test_safe_topic():
    msgs = [{"role": "user", "content": "explain quantum computing"}]
    assert check_blocked(msgs) is None
