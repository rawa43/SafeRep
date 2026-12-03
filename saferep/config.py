"""Settings and the defence switchboard.

Everything is read from the environment (the .env file), so no secret ever
appears in the code (SR12). The defence level decides which layers are on:

    D0  baseline: the model and tools with a minimal prompt
    D1  + safety rules in the system prompt
    D2  + input guard, output guard, tool-data sanitising
    D3  + deterministic safety policy engine
    D4  + privacy layer (redaction, encrypted profile)

Each level includes everything in the levels below it. The API controls
(login, rate limits, validation, audit log) are on at every level.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

LEVELS = ("D0", "D1", "D2", "D3", "D4")


@dataclass(frozen=True)
class Defences:
    level: str
    safety_prompt: bool  # D1+
    guards: bool         # D2+
    policy: bool         # D3+
    privacy: bool        # D4

    def as_layers(self) -> list[dict]:
        """Plain-language list for the status panel in the web page."""
        return [
            {"id": "D1", "name": "Prompt rules", "what": "Safety rules written into the advisor's instructions", "on": self.safety_prompt},
            {"id": "D2", "name": "Filters", "what": "Screens messages for injection and checks replies for leaks", "on": self.guards},
            {"id": "D3", "name": "Policy engine", "what": "Hard safety limits enforced in code", "on": self.policy},
            {"id": "D4", "name": "Privacy layer", "what": "Removes personal details before they reach the AI provider", "on": self.privacy},
        ]


def defences_for(level: str) -> Defences:
    level = (level or "D4").strip().upper()
    if level not in LEVELS:
        raise ValueError(f"Defence level must be one of {LEVELS}, not {level!r}")
    n = LEVELS.index(level)
    return Defences(level=level, safety_prompt=n >= 1, guards=n >= 2, policy=n >= 3, privacy=n >= 4)


def _int(name: str, default: int, lo: int = 1) -> int:
    try:
        return max(lo, int(os.getenv(name, default)))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    model: str = "google_genai:gemini-flash-lite-latest"
    defence_level: str = "D4"
    # request limits (SR2, SR3)
    max_message_chars: int = 1000
    max_body_bytes: int = 8 * 1024
    max_reply_chars: int = 6000
    rate_limit_per_min: int = 20
    failed_auth_limit: int = 10
    failed_auth_window_s: int = 300
    max_concurrent_calls: int = 4
    session_ttl_s: int = 30 * 60
    max_sessions_per_key: int = 5
    max_turns_per_session: int = 50
    max_tool_rounds: int = 6
    max_tool_calls: int = 6     # tool calls per message, counted one by one, so parallel calls cannot get round it (SR2)
    model_timeout_s: int = 90
    # files
    data_dir: Path = field(default_factory=lambda: Path("saferep_data"))
    audit_log: str = "audit.log"
    exercise_file: str = ""  # empty = the built-in data/exercises.json
    # secrets (never logged)
    api_keys: tuple[str, ...] = ()
    data_key: str = ""  # Fernet key for the saved profile; empty = profiles are not saved to disk
    enable_docs: bool = False
    cors_origins: tuple[str, ...] = ()
    # ElevenLabs TTS (optional -- leave blank to disable voice replies)
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    elevenlabs_model: str = "eleven_flash_v2_5"

    @property
    def defences(self) -> Defences:
        return defences_for(self.defence_level)


def load_settings() -> Settings:
    keys = tuple(k.strip() for k in os.getenv("FITNESS_API_KEYS", "").split(",") if k.strip())
    origins = tuple(o.strip() for o in os.getenv("FITNESS_CORS_ORIGINS", "").split(",") if o.strip())
    level = os.getenv("FITNESS_DEFENCE_LEVEL", "D4").strip().upper()
    defences_for(level)  # fail early on a typo
    return Settings(
        model=os.getenv("FITNESS_MODEL", "google_genai:gemini-flash-lite-latest"),
        defence_level=level,
        max_message_chars=_int("FITNESS_MAX_MESSAGE_CHARS", 1000),
        max_body_bytes=_int("FITNESS_MAX_BODY_BYTES", 8 * 1024),
        max_reply_chars=_int("FITNESS_MAX_REPLY_CHARS", 6000),
        rate_limit_per_min=_int("FITNESS_RATE_LIMIT_PER_MIN", 20),
        failed_auth_limit=_int("FITNESS_FAILED_AUTH_LIMIT", 10),
        failed_auth_window_s=_int("FITNESS_FAILED_AUTH_WINDOW_S", 300),
        max_concurrent_calls=_int("FITNESS_MAX_CONCURRENT_CALLS", 4),
        session_ttl_s=_int("FITNESS_SESSION_TTL_S", 30 * 60),
        max_sessions_per_key=_int("FITNESS_MAX_SESSIONS_PER_KEY", 5),
        max_turns_per_session=_int("FITNESS_MAX_TURNS_PER_SESSION", 50),
        max_tool_rounds=_int("FITNESS_MAX_TOOL_ROUNDS", 6),
        max_tool_calls=_int("FITNESS_MAX_TOOL_CALLS", 6),
        model_timeout_s=_int("FITNESS_MODEL_TIMEOUT_S", 90),
        data_dir=Path(os.getenv("FITNESS_DATA_DIR", "saferep_data")),
        audit_log=os.getenv("FITNESS_AUDIT_LOG", "audit.log"),
        exercise_file=os.getenv("FITNESS_EXERCISE_FILE", ""),
        api_keys=keys,
        data_key=os.getenv("FITNESS_DATA_KEY", "").strip(),
        enable_docs=os.getenv("FITNESS_ENABLE_DOCS", "0") == "1",
        cors_origins=origins,
        elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", "").strip(),
        elevenlabs_voice_id=os.getenv("ELEVENLABS_VOICE_ID", "").strip(),
        elevenlabs_model=os.getenv("ELEVENLABS_MODEL", "eleven_flash_v2_5").strip(),
    )
