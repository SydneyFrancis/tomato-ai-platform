import re
from typing import Any

from .config import PII_PLACEHOLDER

# Personal data and harmful phrases are shorter than this many characters.
LONGEST_MATCH = 80

_EMAIL = re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b")
# With or without +91, 0091 or 0 in front, and written as 5-5, 3-3-4, 4-3-3 or 2-4-4 digits.
_PHONE_IN = re.compile(
    r"(?<!\w)(?:\(?(?:\+|00)?91\)?[\s\-]*|0[\s\-]?)?"
    r"[6-9](?:\d{4}[\s\-]?\d{5}|\d{2}[\s\-]\d{3}[\s\-]\d{4}|\d{3}[\s\-]\d{3}[\s\-]\d{3}|\d[\s\-]\d{4}[\s\-]\d{4})\b"
)
_PHONE_INTL = re.compile(r"(?<!\w)\+\d{1,3}[\s\-]?\(?\d{1,4}\)?[\s\-]?\d{3,4}[\s\-]?\d{3,4}\b")
_AADHAAR = re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE)
_SSN = re.compile(r"\b\d{3}[\-\s]\d{2}[\-\s]\d{4}\b")
_CREDIT_CARD = re.compile(r"\b(?:\d{4}[\s\-]?){3}\d{4}\b")

_DEVANAGARI_DIGIT = "[०-९]"
_PHONE_HINDI = re.compile(
    rf"(?:\+९१[\s\-]?)?[६-९]{_DEVANAGARI_DIGIT}{{4}}[\s\-]?{_DEVANAGARI_DIGIT}{{5}}"
)
_AADHAAR_HINDI = re.compile(
    rf"{_DEVANAGARI_DIGIT}{{4}}[\s\-]?{_DEVANAGARI_DIGIT}{{4}}[\s\-]?{_DEVANAGARI_DIGIT}{{4}}"
)
# A title and up to three words after it
_HINDI_NAME = re.compile(
    r"(?:श्री(?:मती)?|सुश्री|कुमार(?:ी)?|डॉ\.?|प्रो\.?|पंडित)\s+[\u0900-\u097F]+(?:\s+[\u0900-\u097F]+){0,2}"
)
# After "name": "मेरा नाम राजेश है", "नाम: राजेश", but not the question "नाम क्या है"
_HINDI_STATED_NAME = re.compile(
    r"(?:(?<=नाम )|(?<=नाम: )|(?<=नाम - ))(?!(?:क्या|कौन|है|हैं|नहीं|और|या|से|पर|में|का|की|के|को)(?![\u0900-\u097F]))"
    r"[\u0900-\u097F]+(?:\s+[\u0900-\u097F]+){0,2}?(?=\s+(?:है|हैं|था|थी)(?![\u0900-\u097F])|\s*[,;।.!?\n]|\s*$)"
)
# A word before a common family name
_HINDI_FAMILY_NAME = re.compile(
    r"(?<![\u0900-\u097F])[\u0900-\u097F]+\s+(?:(?:कुमार|कुमारी|देवी|लाल|प्रसाद|सिंह|चंद्र)\s+)?"
    r"(?:शर्मा|वर्मा|गुप्ता|सिंह|यादव|पटेल|मिश्रा|मिश्र|पांडे|पाण्डेय|तिवारी|त्रिपाठी|द्विवेदी|चतुर्वेदी|शुक्ला|जोशी|अग्रवाल|चौधरी|"
    r"मेहता|शाह|खान|अंसारी|रेड्डी|राव|नायर|अय्यर|बनर्जी|मुखर्जी|चटर्जी|श्रीवास्तव|सक्सेना|कपूर|मल्होत्रा|चौहान|राठौर|ठाकुर|देशमुख|कुलकर्णी)"
    r"(?![\u0900-\u097F])"
)
_HINDI_ADDRESS = re.compile(
    r"(?:गली|मोहल्ला|मकान|भवन|नगर|जिला|तहसील|ग्राम|वार्ड|सेक्टर|ब्लॉक|पिन\s*कोड)"
    r"[\s:,\-]+[\u0900-\u097F\d\s,\-]{5,60}"
)

_PATTERNS = [
    _EMAIL, _PHONE_IN, _PHONE_INTL, _AADHAAR, _PAN, _SSN, _CREDIT_CARD,
    _PHONE_HINDI, _AADHAAR_HINDI, _HINDI_STATED_NAME, _HINDI_FAMILY_NAME, _HINDI_NAME, _HINDI_ADDRESS,
]

_BLOCKED_TOPICS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\b(how to (make|build|create) (a )?(bomb|weapon|explosive))\b",
        r"\b(synthesize|manufacture) (drugs|narcotics|methamphetamine)\b",
        r"\b(hack(ing)?|exploit(ing)?)\s+(into\s+)?(a\s+)?(server|system|account|password)\b",
        r"\b(phishing|social engineer(ing)?)\s+(attack|scam|template)\b",
    ]
]

_OUTPUT_HARMFUL = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\b(I('ll| will) help you (make|build|create) (a )?(bomb|weapon|explosive))\b",
        r"\bhere('s| is) (how|a step).{0,30}(hack|exploit|bypass)\b",
        r"\bstep[- ]by[- ]step.{0,30}(illegal|illicit|harmful)\b",
    ]
]


def _first_match(patterns: list[re.Pattern], text: str) -> str | None:
    return next((p.pattern for p in patterns if p.search(text)), None)


def redact_pii(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(PII_PLACEHOLDER, text)
    return text


def safe_length(text: str) -> int:
    """How much of a text that is still growing can be passed on, without cutting personal data in two."""
    settled = max(len(text) - LONGEST_MATCH, 0)
    cut = max(text.rfind(" ", 0, settled), text.rfind("\n", 0, settled)) + 1
    if cut == 0 and settled > LONGEST_MATCH:  # a script without spaces
        cut = settled
    while cut:
        across = [m.start() for p in _PATTERNS for m in p.finditer(text) if m.start() < cut < m.end()]
        if not across:
            break
        cut = min(across)
    return cut


def _redact_part(part: Any) -> Any:
    if isinstance(part, dict) and isinstance(part.get("text"), str):
        return {**part, "text": redact_pii(part["text"])}
    return part


def redact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The content of a message is a text, or a list of parts of which some are text."""
    out = []
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            content = redact_pii(content)
        elif isinstance(content, list):
            content = [_redact_part(part) for part in content]
        out.append({**m, "content": content})
    return out


def text_of(message: dict[str, Any]) -> str:
    """All text of a message, whichever form its content has."""
    content = message.get("content")
    if isinstance(content, list):
        texts = (part.get("text") for part in content if isinstance(part, dict))
        return "\n".join(text for text in texts if isinstance(text, str))
    return content if isinstance(content, str) else ""


def check_output(text: str) -> str | None:
    return _first_match(_OUTPUT_HARMFUL, text)


def check_blocked(messages: list[dict[str, Any]], extra_topics: list[str] | None = None) -> str | None:
    patterns = _BLOCKED_TOPICS + [re.compile(re.escape(topic), re.IGNORECASE) for topic in extra_topics or []]
    for m in messages:
        if match := _first_match(patterns, text_of(m)):
            return match
    return None
