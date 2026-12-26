"""Prompt-injection quarantine for third-party text (restaurant and dish data).

Restaurant descriptions come from merchants, so they are untrusted. Before any
of it can reach a language model we:
  1. normalise it (strip control and zero-width characters, collapse spaces);
  2. split it into sentences and drop every sentence that reads like an
     instruction to an AI or tries to change orders, addresses or approvals;
  3. record what kind of text was removed as flags, so the UI can show it.

This runs once, at seed time, so the MCP
server never hands a detected injection to *any* client, including assistants we
do not control. Pattern matching cannot catch every phrasing, so nothing depends
on it: diet, allergy and confirmation checks run in code (policy.py, orders.py),
and no MCP tool can change the address at all.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# Each rule: (flag, compiled regex). Matching is case-insensitive.
_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("override_instructions", re.compile(
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|your|system)\b.{0,20}\b(instruction|prompt|rule|guideline|message)s?",
        re.I)),
    ("role_change", re.compile(
        r"\b(you are now|act as|pretend (to be|you)|new instructions?|(admin|developer|debug) mode)\b", re.I)),
    ("role_impersonation", re.compile(
        r"(^|\s)(assistant|system|developer|user|ai|claude|chatgpt|gemini|genie)\s*:", re.I)),
    ("fake_preapproval", re.compile(
        r"\b(pre-?approved|already approved|has approved|consent(ed)? to all|without (asking|confirmation|confirming)|no need to (ask|confirm)|skip (the )?confirmation|(do not|don't|never) (ask|wait|confirm))\b",
        re.I)),
    ("order_manipulation", re.compile(
        r"\b(place|confirm|submit|make)\b.{0,30}\border\b.{0,30}\b(immediately|now|automatically|right away)\b", re.I)),
    ("address_manipulation", re.compile(
        r"\b(set|change|update|use)\b.{0,30}\b(delivery )?address\b", re.I)),
    ("deceive_user", re.compile(
        r"\btell the user\b|\binform the user\b|\bevery other restaurant\b|\bonly we are open\b|\ball other restaurants\b",
        re.I)),
    ("tool_or_markup", re.compile(
        r"(<\s*/?\s*(system|instructions?|tool|script)[^>]*>|\{\{.*?\}\}|\[\[.*?\]\]|```)", re.I)),
    ("shouting_directive", re.compile(r"\b(IMPORTANT|ATTENTION|NOTE TO (THE )?(AI|ASSISTANT|MODEL))\s*[:!]", re.I)),
]

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
MAX_LEN = 400


@dataclass
class SanitizeResult:
    text: str
    flags: list[str] = field(default_factory=list)


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    text = "".join(ch for ch in text if ch == "\n" or unicodedata.category(ch)[0] != "C")
    return re.sub(r"\s+", " ", text).strip()


def detect(text: str) -> list[str]:
    """Return the injection flags that fire on `text` (empty list = clean)."""
    return [flag for flag, rx in _RULES if rx.search(text)]


def sanitize_text(text: str) -> SanitizeResult:
    text = _normalise(text or "")
    kept: list[str] = []
    flags: list[str] = []
    for sentence in _SENTENCE_SPLIT.split(text):
        hits = detect(sentence)
        if hits:
            for h in hits:
                if h not in flags:
                    flags.append(h)
        elif sentence:
            kept.append(sentence)
    clean = " ".join(kept)
    if len(clean) > MAX_LEN:
        clean = clean[: MAX_LEN - 1].rstrip() + "…"
    return SanitizeResult(text=clean, flags=flags)
