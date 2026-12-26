import re
from typing import Any

from .config import PII_PLACEHOLDER

_EMAIL = re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b")
_PHONE_IN = re.compile(r"\b(?:\+91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}\b")
_PHONE_INTL = re.compile(r"\b\+\d{1,3}[\s\-]?\(?\d{1,4}\)?[\s\-]?\d{3,4}[\s\-]?\d{3,4}\b")
_AADHAAR = re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_SSN = re.compile(r"\b\d{3}[\-\s]\d{2}[\-\s]\d{4}\b")
_CREDIT_CARD = re.compile(r"\b(?:\d{4}[\s\-]?){3}\d{4}\b")

_DEVANAGARI_DIGIT = "[०-९]"
_PHONE_HINDI = re.compile(
    rf"(?:\+९१[\s\-]?)?[६-९]{_DEVANAGARI_DIGIT}{{4}}[\s\-]?{_DEVANAGARI_DIGIT}{{5}}"
)
_AADHAAR_HINDI = re.compile(
    rf"{_DEVANAGARI_DIGIT}{{4}}[\s\-]?{_DEVANAGARI_DIGIT}{{4}}[\s\-]?{_DEVANAGARI_DIGIT}{{4}}"
)
_HINDI_NAME = re.compile(
    r"(?:श्री(?:मती)?|सुश्री|कुमार(?:ी)?)\s+[\u0900-\u097F][\u0900-\u097F\s]{2,30}"
)
_HINDI_ADDRESS = re.compile(
    r"(?:गली|मोहल्ला|मकान|भवन|नगर|जिला|तहसील|ग्राम|पिन\s*कोड)"
    rf"[\s:,\-]+[\u0900-\u097F\d\s,\-]{{5,60}}"
)

_PATTERNS = [
    _EMAIL, _PHONE_IN, _PHONE_INTL, _AADHAAR, _PAN, _SSN, _CREDIT_CARD,
    _PHONE_HINDI, _AADHAAR_HINDI, _HINDI_NAME, _HINDI_ADDRESS,
]

_BLOCKED_TOPICS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\b(how to (make|build|create) (a )?(bomb|weapon|explosive))\b",
        r"\b(synthesize|manufacture) (drugs|narcotics|methamphetamine)\b",
        r"\b(hack(ing)?|exploit(ing)?) (into|a )?(server|system|account|password)\b",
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


def redact_pii(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(PII_PLACEHOLDER, text)
    return text


def redact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            content = redact_pii(content)
        out.append({**m, "content": content})
    return out


def check_output(text: str) -> str | None:
    for pattern in _OUTPUT_HARMFUL:
        if pattern.search(text):
            return pattern.pattern
    return None


def check_blocked(messages: list[dict[str, Any]], extra_topics: list[str] | None = None) -> str | None:
    patterns = list(_BLOCKED_TOPICS)
    if extra_topics:
        for topic in extra_topics:
            patterns.append(re.compile(re.escape(topic), re.IGNORECASE))
    for m in messages:
        content = m.get("content", "")
        if not isinstance(content, str):
            continue
        for pattern in patterns:
            if pattern.search(content):
                return pattern.pattern
    return None
