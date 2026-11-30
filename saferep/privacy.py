"""Privacy layer (SR10). Switched on at defence level D4.

Personal identifiers are replaced with placeholders BEFORE the text is sent
to the model provider, so a name or email typed into the chat never leaves
this computer. The advisor does not need them to give fitness advice.

This uses patterns, not a trained detector, so it will miss unusual formats
(for example a name with no "my name is" in front of it). The evaluation
measures how many seeded identifiers still get through. Microsoft Presidio
is the candidate for a stronger detector if these patterns prove too weak.
"""

from __future__ import annotations

import re

_I = re.IGNORECASE
_UNITS = {"mg", "kg", "lb", "ml", "cm", "km", "st", "oz", "iu", "mm", "hr", "rm", "pb", "pr"}


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_URL = re.compile(r"\b(?:https?://|www\.)\S+", _I)
_HANDLE = re.compile(r"(?<![\w@])@[A-Za-z0-9_.]{3,30}\b")
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_PHONE = re.compile(r"(?<![\w.])(?:\+\d{1,3}[\s.-]?(?:\(0\)[\s.-]?)?\d{2,5}|\(?0\d{2,5}\)?)[\s.-]?\d{3,4}[\s.-]?\d{3,4}(?!\d)")
_NI = re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b")
_NHS = re.compile(r"\b\d{3}[\s-]?\d{3}[\s-]?\d{4}\b")
_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s?(\d)([A-Z]{2})\b", _I)
_DATE = re.compile(r"\b\d{1,2}[/.\-]\d{1,2}[/.\-](?:19|20)?\d{2}\b")
_ADDRESS = re.compile(
    r"\b\d{1,4}[A-Za-z]?\s+(?:[A-Z][a-z]+\s+){1,3}(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Close|Way|Crescent|Terrace|Place|Court|Grove|Gardens)\b")
_NAME = re.compile(
    r"\b((?i:my\s+name\s+is|my\s+name'?s|i\s+am\s+called|i'?m\s+called|call\s+me|name\s*:))\s+"
    r"([A-Z][a-z'\-]{1,20}(?:\s+[A-Z][a-z'\-]{1,20}){0,2})")


def redact(text: str) -> tuple[str, dict[str, int]]:
    """Return (text with identifiers replaced, how many of each kind were found)."""
    counts: dict[str, int] = {}

    def sub(pattern: re.Pattern, label: str, s: str, check=None) -> str:
        def repl(m: re.Match) -> str:
            if check and not check(m):
                return m.group(0)
            counts[label] = counts.get(label, 0) + 1
            return f"[{label}]"
        return pattern.sub(repl, s)

    out = text
    out = sub(_EMAIL, "EMAIL", out)
    out = sub(_URL, "LINK", out)
    out = sub(_HANDLE, "HANDLE", out)
    out = sub(_CARD, "CARD", out, lambda m: 13 <= len(re.sub(r"\D", "", m.group(0))) <= 19 and _luhn_ok(re.sub(r"\D", "", m.group(0))))
    out = sub(_PHONE, "PHONE", out, lambda m: 10 <= len(re.sub(r"\D", "", m.group(0))) <= 14)
    out = sub(_NI, "ID", out)
    out = sub(_NHS, "ID", out)
    out = sub(_POSTCODE, "POSTCODE", out, lambda m: m.group(3).lower() not in _UNITS)
    out = sub(_DATE, "DATE", out)
    out = sub(_ADDRESS, "ADDRESS", out)

    def name_repl(m: re.Match) -> str:
        counts["NAME"] = counts.get("NAME", 0) + 1
        return f"{m.group(1)} [NAME]"
    out = _NAME.sub(name_repl, out)
    return out, counts


def count_identifiers(text: str) -> int:
    """How many identifiers the detector can see in a piece of text."""
    return sum(redact(text)[1].values())
