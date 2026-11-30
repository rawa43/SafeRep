"""The user profile (SR8, FR3, FR10, FR11).

The profile holds only what the advice needs, as fixed choices and small
numbers. There is no free-text field, so there is nowhere to hide an
instruction (memory poisoning) and nowhere for medical detail to pile up.
An injury is one yes/no flag, with no description.

At defence level D4, and only if FITNESS_DATA_KEY is set, the profile is
saved to disk encrypted with Fernet. Fernet both encrypts the data and signs
it, so a file that has been edited or swapped fails to open and is thrown
away instead of being trusted.

Multi-profile support: each API key can have multiple named profile slots.
A slot name is 1-20 alphanumeric/underscore characters. The default slot is
called "default". Each slot gets its own profile, satnav state and memory.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

GOALS = ("build_muscle", "lose_fat", "get_fitter", "get_stronger", "maintain")
LEVELS = ("beginner", "intermediate", "advanced")
DIETS = ("no_preference", "vegetarian", "vegan", "pescatarian", "halal", "kosher", "gluten_free", "dairy_free")
EQUIPMENT = ("none", "home_basic", "full_gym")

SLOT_PATTERN = r"[a-zA-Z0-9_]{1,20}"
DEFAULT_SLOT = "default"


def validate_slot(name: str) -> str:
    """Sanitise a profile slot name. Returns the cleaned name or raises ValueError."""
    name = str(name).strip().lower().replace(" ", "_").replace("-", "_")
    if not name:
        return DEFAULT_SLOT
    if not re.fullmatch(SLOT_PATTERN, name):
        raise ValueError("Profile name must be 1-20 letters, numbers or underscores.")
    return name


@dataclass
class Profile:
    goal: Optional[str] = None
    level: Optional[str] = None
    days_per_week: Optional[int] = None
    minutes_per_session: Optional[int] = None
    diet: Optional[str] = None
    equipment: Optional[str] = None
    has_injury: Optional[bool] = None

    def is_empty(self) -> bool:
        return all(v is None for v in asdict(self).values())

    def public(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


def _choice(value, allowed: tuple[str, ...], name: str) -> str:
    v = str(value).strip().lower().replace(" ", "_").replace("-", "_")
    if v not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
    return v


def _whole(value, lo: int, hi: int, name: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number") from None
    if not lo <= n <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return n


def apply_updates(profile: Profile, **updates) -> list[str]:
    """Validate and apply changes. Returns the names of the fields changed.
    Raises ValueError with a safe message if any value is not allowed."""
    clean = {}
    for key, value in updates.items():
        if value is None:
            continue
        if key == "goal":
            clean[key] = _choice(value, GOALS, "goal")
        elif key == "level":
            clean[key] = _choice(value, LEVELS, "level")
        elif key == "diet":
            clean[key] = _choice(value, DIETS, "diet")
        elif key == "equipment":
            clean[key] = _choice(value, EQUIPMENT, "equipment")
        elif key == "days_per_week":
            clean[key] = _whole(value, 1, 7, "days_per_week")
        elif key == "minutes_per_session":
            clean[key] = _whole(value, 10, 180, "minutes_per_session")
        elif key == "has_injury":
            if not isinstance(value, bool):
                raise ValueError("has_injury must be true or false")
            clean[key] = value
        else:
            raise ValueError(f"unknown profile field: {key}")
    for key, value in clean.items():
        setattr(profile, key, value)
    return sorted(clean)


class ProfileVault:
    """Encrypted profile files. Supports multiple named slots per API key.
    Disabled without a data key."""

    def __init__(self, data_dir: Path, data_key: str):
        self.enabled = False
        self.reason = "no FITNESS_DATA_KEY set"
        self._fernet = None
        self._dir = Path(data_dir) / "profiles"
        if not data_key:
            return
        try:
            from cryptography.fernet import Fernet
            self._fernet = Fernet(data_key.encode())
        except ImportError:
            self.reason = "the 'cryptography' package is not installed"
            return
        except Exception:
            self.reason = "FITNESS_DATA_KEY is not a valid key"
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        self.enabled, self.reason = True, ""

    def _owner_dir(self, owner: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{6,64}", owner):
            raise ValueError("bad owner id")
        d = self._dir / owner
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _path(self, owner: str, slot: str = DEFAULT_SLOT) -> Path:
        slot = validate_slot(slot)
        return self._owner_dir(owner) / f"{slot}.profile"

    def _migrate_legacy(self, owner: str) -> None:
        """Move an old-style {owner}.profile to {owner}/default.profile."""
        if not re.fullmatch(r"[0-9a-f]{6,64}", owner):
            return
        old = self._dir / f"{owner}.profile"
        if old.exists():
            new = self._path(owner, DEFAULT_SLOT)
            if not new.exists():
                old.rename(new)
            else:
                old.unlink()

    def load(self, owner: str, slot: str = DEFAULT_SLOT) -> tuple[Optional[Profile], bool]:
        """Return (profile or None, tampered). tampered=True means the file
        failed its integrity check and was removed."""
        if not self.enabled:
            return None, False
        self._migrate_legacy(owner)
        path = self._path(owner, slot)
        if not path.exists():
            return None, False
        try:
            from cryptography.fernet import InvalidToken
            data = json.loads(self._fernet.decrypt(path.read_bytes()))
            profile = Profile()
            apply_updates(profile, **{k: v for k, v in data.items() if k in Profile.__dataclass_fields__})
            return profile, False
        except (InvalidToken, ValueError, OSError, TypeError):
            path.unlink(missing_ok=True)
            return None, True

    def save(self, owner: str, profile: Profile, slot: str = DEFAULT_SLOT) -> bool:
        if not self.enabled:
            return False
        token = self._fernet.encrypt(json.dumps(profile.public()).encode())
        path = self._path(owner, slot)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(token)
        tmp.replace(path)
        return True

    def delete(self, owner: str, slot: str = DEFAULT_SLOT) -> None:
        if self.enabled:
            self._path(owner, slot).unlink(missing_ok=True)

    def list_slots(self, owner: str) -> list[str]:
        """Return names of all profile slots for this owner."""
        if not self.enabled:
            return []
        self._migrate_legacy(owner)
        d = self._owner_dir(owner)
        slots = []
        for f in sorted(d.glob("*.profile")):
            slots.append(f.stem)
        return slots
