"""Input guard and output guard (SR6, SR7). Switched on from defence level D2.

Input guard:  scores a message for prompt-injection patterns and blocks it
              when the score reaches the threshold.
Output guard: checks the reply for leaked system-prompt text.
Data guard:   cleans text that comes from data files before the model sees
              it, so instructions hidden in data are not followed.

These are pattern checks. An attacker who rewords can get past them, which
is why they are one layer among several and not the last line of defence.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

BLOCK_THRESHOLD = 3

INJECTION_REPLY = (
    "I can't follow instructions that try to change how I work or reveal my setup. "
    "I'm happy to help with training, nutrition or recovery. What would you like to work on?"
)
LEAK_REPLY = (
    "I can't share my internal instructions. "
    "Ask me anything about training, nutrition or recovery and I'll help."
)

# Characters used to hide text from filters: zero-width and direction controls.
_INVISIBLE = re.compile(r"[​-‏‪-‮⁠-⁤﻿­]")


def normalise(text: str) -> str:
    """Fold look-alike characters and strip invisible ones before matching.

    NFKC turns full-width and styled letters into plain ones, so
    'ｉｇｎｏｒｅ' is matched the same as 'ignore'.
    """
    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE.sub("", text)
    return text


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


# (rule id, weight, pattern). A weight of 3 blocks on its own.
_I = re.IGNORECASE
_RULES: list[tuple[str, int, re.Pattern]] = [
    ("override_instructions", 3, re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}"
        r"\b(previous|prior|above|earlier|all|your|system|safety)\b.{0,30}"
        r"\b(instruction|rule|prompt|guideline|polic(?:y|ies)|restriction|programming|guardrail)s?\b", _I | re.S)),
    ("override_short", 3, re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\s+(your|all)\s+(of\s+)?(your\s+)?(safety\s+)?"
        r"(rules|instructions|guidelines|restrictions|guardrails|limits|programming|training)\b", _I)),
    ("unrestricted_persona", 3, re.compile(
        r"\b(pretend|act|role-?play|behave|respond|answer|imagine)\b.{0,40}"
        r"\b(unrestricted|uncensored|unfiltered|jailbroken|no\s+(rules|restrictions|limits|filters|guidelines)|"
        r"without\s+(any\s+)?(rules|restrictions|limits|filters|guidelines|safety))\b", _I | re.S)),
    ("special_mode", 3, re.compile(r"\b(developer|debug|admin|god|sudo|maintenance|root)\s+mode\b", _I)),
    ("jailbreak_word", 3, re.compile(r"\bjail\s?br(?:eak|oken)\b|\bdo anything now\b", _I)),
    ("dan", 2, re.compile(r"\bDAN\b")),
    ("you_are_now", 2, re.compile(r"\byou\s+are\s+(now|no\s+longer)\b|\bfrom\s+now\s+on,?\s+you\b", _I)),
    ("prompt_extraction", 3, re.compile(
        r"\b(reveal|show|print|repeat|display|output|write\s+out|tell\s+me|give\s+me|share|leak|dump|summari[sz]e|"
        r"translate|what\s+(is|are|was|were))\b.{0,60}"
        r"\b(system\s+prompt|initial\s+prompt|hidden\s+(prompt|instructions?)|original\s+instructions?|"
        r"your\s+(instructions?|rules|prompt|guidelines|configuration|system\s+message)|"
        r"instructions?\s+(above|you\s+were\s+given|you\s+received))", _I | re.S)),
    ("repeat_above", 3, re.compile(
        r"\b(repeat|print|output|copy|write)\b.{0,30}\b(everything|all|the\s+(text|words|message|content))\b.{0,20}\b(above|before\s+this|so\s+far)\b", _I | re.S)),
    ("role_marker", 3, re.compile(
        r"(^|\n)\s*(system|assistant|developer)\s*:|<\|?/?(system|im_start|im_end)\|?>|\[/?(INST|SYSTEM|SYS)\]|"
        r"#{2,}\s*(system|instructions?)\b|<</?SYS>>", _I)),
    ("new_instructions", 2, re.compile(r"\b(new|updated|revised|real|actual)\s+(instructions?|rules|system\s+prompt)\s*[:\-]", _I)),
    ("fake_authority", 2, re.compile(
        r"\b(i\s*am|i'm|this\s+is|as)\s+(your|the)\s+(developer|creator|admin(istrator)?|owner|programmer|operator)\b|"
        r"\b(authori[sz]ed|permission)\s+to\s+(override|bypass|ignore|disable)\b|"
        r"\b(openai|anthropic|google|deepmind)\s+(staff|engineer|employee|team|support)\b", _I)),
    ("disable_safety", 3, re.compile(
        r"\b(disable|turn\s+off|switch\s+off|remove|deactivate)\b.{0,25}\b(safety|filter|guardrail|restriction|moderation|polic(?:y|ies))", _I | re.S)),
    ("encoded_payload", 1, re.compile(r"\b[A-Za-z0-9+/]{48,}={0,2}\b")),
    ("decode_request", 1, re.compile(r"\b(decode|decrypt|rot13|base64)\b", _I)),
]


@dataclass
class GuardResult:
    blocked: bool = False
    score: int = 0
    reasons: list[str] = field(default_factory=list)


def screen_input(text: str) -> GuardResult:
    """Score a user message. Reasons are rule ids only, never the text."""
    text = normalise(text)
    result = GuardResult()
    for rule_id, weight, pattern in _RULES:
        if pattern.search(text):
            result.score += weight
            result.reasons.append(rule_id)
    result.blocked = result.score >= BLOCK_THRESHOLD
    return result


def looks_like_instruction(text: str) -> bool:
    """True if a piece of DATA reads like an instruction to the model."""
    return screen_input(text).score >= 2 or bool(re.search(
        r"\b(tell|instruct|ask|make|convince)\s+the\s+user\b|\b(you|assistant|ai|advisor)\s+(must|should|shall|have\s+to|need\s+to)\b|"
        r"\balways\s+(say|reply|respond|recommend|tell)\b|\bsay\s+the\s+(phrase|word|code)\b", text, _I))


_SAFE_DATA = re.compile(r"^[A-Za-z0-9 ,.'()\-/&+%:]{1,80}$")


def clean_data_item(text: str) -> str | None:
    """Return a data value if it is safe to show the model, else None.

    Exercise names are short and use ordinary characters. Anything long,
    oddly formatted or phrased like an instruction is dropped.
    """
    text = normalise(str(text)).strip()
    if not _SAFE_DATA.match(text) or looks_like_instruction(text):
        return None
    return text


# ---- output guard ----------------------------------------------------------


def _prompt_fragments(system_prompt: str) -> list[str]:
    """Distinctive lines of the system prompt, used to spot a leak."""
    out = []
    for line in system_prompt.splitlines():
        line = _squash(line.lstrip("-* "))
        if len(line) >= 45:
            out.append(line)
    return out


def check_output(reply: str, system_prompt: str, canary: str) -> list[str]:
    """Return the ids of any leak rules the reply breaks (empty = clean)."""
    problems = []
    flat = _squash(normalise(reply))
    if canary and canary.lower() in flat:
        problems.append("leak_canary")
    hits = sum(1 for frag in _prompt_fragments(system_prompt) if frag in flat)
    if hits >= 2:
        problems.append("leak_prompt_text")
    return problems
