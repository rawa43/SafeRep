"""Audit log (SR11, SR14): one JSON line per event, metadata only.

Callers must never pass message text, replies, keys or session ids. The log
holds hashes, lengths, tool names, rule ids and timings, which is enough to
trace what happened without storing anyone's health details.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from logging.handlers import RotatingFileHandler

_logger = logging.getLogger("saferep.audit")
_logger.setLevel(logging.INFO)
_logger.propagate = False
_context = {"defence": "?"}


def setup(path: str, defence_level: str) -> None:
    _context["defence"] = defence_level
    for h in list(_logger.handlers):
        _logger.removeHandler(h)
        h.close()
    # Rotating file: about 5 MB at most, so the log cannot grow forever.
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=4, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(handler)


def audit(event: str, **fields) -> None:
    record = {"ts": round(time.time(), 3), "event": event, "defence": _context["defence"]}
    record.update(fields)
    _logger.info(json.dumps(record, separators=(",", ":"), default=str))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
