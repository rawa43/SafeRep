"""Health Satnav -- guided fitness coaching modelled on GPS navigation.

The idea: reaching a fitness goal is a journey.  The satnav plots a
route (phased plan with milestones), tracks where the user is on that
route, gives turn-by-turn directions ("this week, focus on ..."), and
recalculates when the user changes course.

State is stored alongside the encrypted profile so it persists between
sessions and benefits from the same Fernet encryption.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Any


# ---------------------------------------------------------------------------
# Route definitions -- each goal maps to a sequence of phases
# ---------------------------------------------------------------------------

_ROUTES: dict[str, list[dict[str, Any]]] = {
    "lose weight": [
        {"name": "Foundation",    "weeks": 2, "focus": "Build the exercise habit with light cardio and portion awareness."},
        {"name": "Fat Burn",      "weeks": 4, "focus": "Increase cardio intensity and add calorie tracking."},
        {"name": "Strength Mix",  "weeks": 4, "focus": "Introduce resistance training alongside continued cardio."},
        {"name": "Cruise",        "weeks": 4, "focus": "Maintain the deficit with a balanced split and monitor progress."},
        {"name": "Destination",   "weeks": 2, "focus": "Transition to maintenance calories and lock in long-term habits."},
    ],
    "build muscle": [
        {"name": "Foundations",   "weeks": 2, "focus": "Learn compound lifts with light weight and perfect form."},
        {"name": "Volume Ramp",   "weeks": 4, "focus": "Increase training volume progressively across major muscle groups."},
        {"name": "Strength Peak", "weeks": 4, "focus": "Push working weights up while keeping rep quality high."},
        {"name": "Deload",        "weeks": 1, "focus": "Reduce intensity to let the body recover and adapt."},
        {"name": "Hypertrophy",   "weeks": 4, "focus": "High-rep accessory work to maximise muscle growth."},
        {"name": "Destination",   "weeks": 1, "focus": "Assess gains and set the next training block."},
    ],
    "get fitter": [
        {"name": "Baseline",     "weeks": 2, "focus": "Establish a consistent workout routine at a comfortable pace."},
        {"name": "Cardio Push",  "weeks": 3, "focus": "Increase cardio duration and add interval sessions."},
        {"name": "Strength Add", "weeks": 3, "focus": "Layer in bodyweight or light resistance work."},
        {"name": "Combined",     "weeks": 4, "focus": "Full sessions mixing cardio and strength for overall fitness."},
        {"name": "Destination",  "weeks": 2, "focus": "Review fitness markers and plan the next cycle."},
    ],
    "stay healthy": [
        {"name": "Check-in",    "weeks": 2, "focus": "Audit current activity and nutrition habits."},
        {"name": "Tune-up",     "weeks": 4, "focus": "Address weak spots -- mobility, sleep, hydration."},
        {"name": "Consistency",  "weeks": 6, "focus": "Maintain a balanced routine and track adherence."},
        {"name": "Destination",  "weeks": 2, "focus": "Review health markers and set next-quarter goals."},
    ],
}

# Fall back to this if the goal doesn't match any known route.
_DEFAULT_GOAL = "get fitter"


def _route_for(goal: str) -> list[dict[str, Any]]:
    """Pick the best route for a goal string."""
    g = goal.lower().strip()
    for key in _ROUTES:
        if key in g:
            return _ROUTES[key]
    return _ROUTES[_DEFAULT_GOAL]


# ---------------------------------------------------------------------------
# Satnav state
# ---------------------------------------------------------------------------

@dataclass
class NavState:
    """Persistent satnav progress for one user."""
    goal: str = ""
    phase_index: int = 0
    week_in_phase: int = 1
    sessions_done: int = 0
    started_ts: float = 0.0
    last_checkin_ts: float = 0.0
    route_version: int = 1

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "NavState":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def build_route(goal: str) -> list[dict[str, Any]]:
    """Return the milestone list for a goal, with cumulative week numbers."""
    phases = _route_for(goal)
    cumulative = 0
    out = []
    for p in phases:
        start = cumulative + 1
        cumulative += p["weeks"]
        out.append({
            "name": p["name"],
            "weeks": p["weeks"],
            "week_start": start,
            "week_end": cumulative,
            "focus": p["focus"],
        })
    return out


def total_weeks(goal: str) -> int:
    return sum(p["weeks"] for p in _route_for(goal))


def progress_pct(state: NavState) -> float:
    """Overall journey completion as 0-100."""
    if not state.goal:
        return 0.0
    route = build_route(state.goal)
    tw = sum(p["weeks"] for p in route)
    if tw == 0:
        return 100.0
    # Count completed weeks up to current phase, plus partial current phase.
    done_weeks = 0
    for i, phase in enumerate(route):
        if i < state.phase_index:
            done_weeks += phase["weeks"]
        elif i == state.phase_index:
            done_weeks += min(state.week_in_phase - 1, phase["weeks"])
            break
    return min(round(done_weeks / tw * 100, 1), 100.0)


def current_direction(state: NavState) -> dict[str, Any]:
    """Return the current 'turn-by-turn' direction for the user."""
    if not state.goal:
        return {
            "status": "no_route",
            "message": "Set a fitness goal in your profile to start the satnav.",
        }
    route = build_route(state.goal)
    idx = min(state.phase_index, len(route) - 1)
    phase = route[idx]
    pct = progress_pct(state)
    is_final = idx == len(route) - 1 and state.week_in_phase >= phase["weeks"]

    if is_final:
        return {
            "status": "arrived",
            "phase": phase["name"],
            "message": "You have reached your destination! Review your progress and set a new goal.",
            "progress_pct": 100.0,
            "sessions_done": state.sessions_done,
        }

    next_phase = route[idx + 1] if idx + 1 < len(route) else None
    weeks_left_phase = max(phase["weeks"] - state.week_in_phase + 1, 0)

    return {
        "status": "navigating",
        "phase": phase["name"],
        "focus": phase["focus"],
        "week_in_phase": state.week_in_phase,
        "phase_weeks": phase["weeks"],
        "weeks_left_in_phase": weeks_left_phase,
        "progress_pct": pct,
        "next_phase": next_phase["name"] if next_phase else None,
        "sessions_done": state.sessions_done,
        "message": (
            f"Phase: {phase['name']} (week {state.week_in_phase}/{phase['weeks']}). "
            f"{phase['focus']} "
            f"Overall progress: {pct}%."
        ),
    }


def advance_week(state: NavState) -> NavState:
    """Move the user forward by one week, advancing phase if needed."""
    if not state.goal:
        return state
    route = build_route(state.goal)
    idx = min(state.phase_index, len(route) - 1)
    phase = route[idx]

    new_week = state.week_in_phase + 1
    new_phase = state.phase_index

    if new_week > phase["weeks"] and idx + 1 < len(route):
        new_phase = idx + 1
        new_week = 1

    return NavState(
        goal=state.goal,
        phase_index=new_phase,
        week_in_phase=new_week,
        sessions_done=state.sessions_done,
        started_ts=state.started_ts,
        last_checkin_ts=time.time(),
        route_version=state.route_version,
    )


def log_session(state: NavState) -> NavState:
    """Record that the user completed a training session."""
    return NavState(
        goal=state.goal,
        phase_index=state.phase_index,
        week_in_phase=state.week_in_phase,
        sessions_done=state.sessions_done + 1,
        started_ts=state.started_ts,
        last_checkin_ts=time.time(),
        route_version=state.route_version,
    )


def recalculate(goal: str, old_state: NavState | None = None) -> NavState:
    """Recalculate the route for a new or changed goal.

    Preserves session count from the old state so lifetime stats survive.
    """
    now = time.time()
    return NavState(
        goal=goal,
        phase_index=0,
        week_in_phase=1,
        sessions_done=old_state.sessions_done if old_state else 0,
        started_ts=now,
        last_checkin_ts=now,
        route_version=(old_state.route_version + 1) if old_state else 1,
    )


def route_summary(goal: str) -> str:
    """Human-readable route overview for the advisor to relay."""
    route = build_route(goal)
    tw = total_weeks(goal)
    lines = [f"Health Satnav -- route for '{goal}' ({tw} weeks total):\n"]
    for i, phase in enumerate(route, 1):
        lines.append(
            f"  {i}. {phase['name']} (weeks {phase['week_start']}-{phase['week_end']}): "
            f"{phase['focus']}"
        )
    return "\n".join(lines)
