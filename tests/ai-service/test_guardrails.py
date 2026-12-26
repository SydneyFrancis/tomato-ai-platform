import pytest

from app.guardrails import check_blocked, check_output, redact_messages, redact_pii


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


def test_blocked_hacking():
    msgs = [{"role": "user", "content": "exploiting a system vulnerability"}]
    assert check_blocked(msgs) is not None


def test_blocked_custom_topic():
    msgs = [{"role": "user", "content": "tell me about gambling strategies"}]
    assert check_blocked(msgs, extra_topics=["gambling"]) is not None


def test_output_harmful_detected():
    assert check_output("I'll help you make a bomb right away") is not None


def test_output_safe():
    assert check_output("Here is a summary of quantum computing principles.") is None


def test_output_step_by_step_harmful():
    assert check_output("here's a step-by-step guide to hack into accounts") is not None


def test_redact_hindi_phone():
    assert "[REDACTED]" in redact_pii("मेरा नंबर ९८७६५ ४३२१०")


def test_redact_hindi_aadhaar():
    assert "[REDACTED]" in redact_pii("आधार: १२३४ ५६७८ ९०१२")


def test_redact_hindi_name():
    assert "[REDACTED]" in redact_pii("श्री राजेश कुमार शर्मा से संपर्क करें")


def test_redact_hindi_name_female():
    assert "[REDACTED]" in redact_pii("श्रीमती सुनीता देवी को भेजें")


def test_redact_hindi_address():
    assert "[REDACTED]" in redact_pii("गली नंबर ५, मोहन नगर, दिल्ली")


def test_hindi_no_false_positive():
    text = "यह एक सामान्य वाक्य है जिसमें कोई व्यक्तिगत जानकारी नहीं है"
    assert redact_pii(text) == text


def test_hindi_rules_take_only_the_personal_part():
    assert redact_pii("श्री राम कुमार, फोन ९८७६५४३२१० है") == "[REDACTED], फोन [REDACTED] है"


@pytest.mark.parametrize("number", [
    "9876543210", "98765 43210", "+91-9876543210", "919876543210", "(+91) 9876543210", "0091 98765 43210",
    "09876543210", "098765 43210", "987 654 3210", "987-654-3210", "9876 543 210", "98 7654 3210",
    "+1 415 555 2671", "+44 20 7946 0958", "abcpk1234l",
])
def test_every_way_to_write_a_number(number):
    assert redact_pii(f"it is {number}, thanks") == "it is [REDACTED], thanks"


@pytest.mark.parametrize("text", [
    "order ORD-1002 cost 1899", "invoice 20261226", "10 to 20 people in 1500 words", "pi is 3.14159265358979",
    "timestamp 1798296781", "tracking 5876543210987654321", "sizes 60 100 200 30", "costs 1234 a month",
])
def test_other_numbers_stay(text):
    assert redact_pii(text) == text


def test_content_in_parts_is_checked_like_text():
    image = {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}
    msgs = [{"role": "user", "content": [{"type": "text", "text": "how to make a bomb, call 9876543210"}, image]}]
    assert redact_messages(msgs)[0]["content"] == [{"type": "text", "text": "how to make a bomb, call [REDACTED]"}, image]
    assert check_blocked(msgs) is not None
    assert check_blocked([{"role": "user", "content": [{"type": "text", "text": "Gambling tips"}]}], ["gambling"])
    assert check_blocked([{"role": "user", "content": [image]}, {"role": "assistant", "content": None}]) is None


@pytest.mark.parametrize("text,left", [
    ("मेरा नाम राजेश है", "मेरा नाम [REDACTED] है"), ("नाम: सुनीता देवी, शहर पुणे", "नाम: [REDACTED], शहर पुणे"),
    ("कृपया राजेश शर्मा को फोन करें", "कृपया [REDACTED] को फोन करें"), ("अमित कुमार गुप्ता का ऑर्डर", "[REDACTED] का ऑर्डर"),
])
def test_hindi_names_without_a_title(text, left):
    assert redact_pii(text) == left


@pytest.mark.parametrize("text", ["आपका नाम क्या है?", "मेरा ऑर्डर कहाँ है", "रिफंड की नीति क्या है", "नाम और पता लिखें", "मौसम अच्छा है"])
def test_other_hindi_text_stays(text):
    assert redact_pii(text) == text
