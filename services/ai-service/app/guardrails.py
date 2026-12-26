import logging
import re
from typing import Any

import httpx

from .config import PII_PLACEHOLDER

log = logging.getLogger(__name__)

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

_PATTERNS = [
    _EMAIL, _PHONE_IN, _PHONE_INTL, _AADHAAR, _PAN, _SSN, _CREDIT_CARD,
    _PHONE_HINDI, _AADHAAR_HINDI,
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


_HAS_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_HINDI_PII_PROMPT = (
    "Extract ALL personally identifiable information (PII) from this Hindi/Devanagari text. "
    "PII includes: person names (with or without titles like श्री, डॉ, etc), "
    "phone numbers (in any format), physical addresses, village/city/district names when part of an address, "
    "Aadhaar numbers, PAN numbers, email addresses, and any other identifying information. "
    "Return ONLY the exact PII text spans as a pipe-separated list. "
    "Example: श्री राम कुमार|गली नंबर 5 मोहल्ला सदर|9876543210\n"
    "If no PII found, return exactly: NONE\n\nText: {text}"
)
_LLM_PII_URL = "http://localhost:8787/v1/chat/completions"


def _first_match(patterns: list[re.Pattern], text: str) -> str | None:
    return next((p.pattern for p in patterns if p.search(text)), None)


def _llm_hindi_pii(text: str) -> list[str]:
    """Call local LLM to detect Hindi PII — primary detector for Devanagari text."""
    try:
        resp = httpx.post(_LLM_PII_URL, json={
            "model": "qwen2.5",
            "messages": [{"role": "user", "content": _HINDI_PII_PROMPT.format(text=text[:800])}],
            "max_tokens": 300, "temperature": 0,
        }, timeout=8)
        answer = resp.json()["choices"][0]["message"]["content"].strip()
        if "NONE" in answer.upper() and len(answer) < 10:
            return []
        entities = [v.strip() for v in answer.split("|") if v.strip() and len(v.strip()) > 1]
        return [e for e in entities if e in text]
    except Exception as exc:
        log.debug("Hindi LLM PII check failed: %s", exc)
        return []


def redact_pii(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(PII_PLACEHOLDER, text)
    if _HAS_DEVANAGARI.search(text):
        for entity in _llm_hindi_pii(text):
            text = text.replace(entity, PII_PLACEHOLDER)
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
    return _first_match(_OUTPUT_HARMFUL, text)


def check_blocked(messages: list[dict[str, Any]], extra_topics: list[str] | None = None) -> str | None:
    patterns = _BLOCKED_TOPICS + [re.compile(re.escape(topic), re.IGNORECASE) for topic in extra_topics or []]
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str) and (match := _first_match(patterns, content)):
            return match
    return None
