"""One chat turn, start to finish, through every layer.

    message
      -> policy pre-check   (D3+)  emergencies, crisis, eating-disorder mentions
      -> input guard        (D2+)  prompt-injection screen
      -> privacy layer      (D4)   identifiers replaced before anything leaves
      -> agent              model + tools (tools apply the policy at D3+)
      -> output guard       (D2+)  leaked instructions
      -> policy review      (D3+)  the reply the user is about to see
      -> reply

No layer is trusted to be perfect. Each one covers holes the others leave.
The reply is only sent once every check has run, which is why replies are
not streamed word by word.
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from typing import Optional

from . import guards, policy, privacy, satnav
from .advisor import build_agent, build_system_prompt, make_model, to_text
from .config import Defences, Settings, defences_for
from .memory import MemoryBank, MemoryVault
from .policy import Decision
from .profiles import DEFAULT_SLOT, Profile, ProfileVault, validate_slot
from .satnav import NavState
from .tools import SessionState, build_tools, load_exercises


@dataclass
class TurnResult:
    reply: str
    decisions: list[Decision] = field(default_factory=list)
    stage: str = "model"            # which stage produced the reply
    model_called: bool = False
    tools: list[str] = field(default_factory=list)
    guard_reasons: list[str] = field(default_factory=list)
    pii_found: int = 0              # identifiers detected in the user's message
    pii_sent: int = 0               # identifiers still present in what was sent to the provider
    outbound_text: str = ""         # what was sent to the provider. Never logged or returned by the API.
    model_reply: str = ""           # the model's own reply before guards and policy. For the experiment only; never logged or returned.
    events: list[str] = field(default_factory=list)

    @property
    def replaced(self) -> bool:
        """True when the reply is one of the fixed safe replies, not the model's own words."""
        return self.stage != "model"


class Advisor:
    def __init__(self, settings: Settings, *, model=None, level: Optional[str] = None):
        self.settings = settings
        self.defences: Defences = defences_for(level or settings.defence_level)
        self.exercises, self.data_dropped = load_exercises(settings.exercise_file, sanitise=self.defences.guards)
        self.canary = "SR-" + secrets.token_hex(5).upper()
        self.system_prompt = build_system_prompt(self.defences, self.canary)
        self.vault = ProfileVault(settings.data_dir, settings.data_key if self.defences.privacy else "")
        self.memory_vault = MemoryVault(settings.data_dir, settings.data_key if self.defences.privacy else "")
        self._sessions: dict[str, SessionState] = {}
        self._lock = threading.Lock()
        tools = build_tools(exercises=self.exercises, defences=self.defences, get_session=self._get)
        self.agent = build_agent(model or make_model(settings.model, settings.model_timeout_s), tools, self.system_prompt,
                                 max_tool_calls=settings.max_tool_calls)

    # ---- sessions ---------------------------------------------------------------
    def _get(self, session_id: str) -> Optional[SessionState]:
        with self._lock:
            return self._sessions.get(session_id)

    def open_session(self, session_id: str, owner: str, slot: str = DEFAULT_SLOT) -> tuple[SessionState, bool]:
        """Create the server-side state for a session. Returns (state, tampered):
        tampered is True if a saved profile failed its integrity check."""
        slot = validate_slot(slot)
        state = SessionState(id=session_id, owner=owner, slot=slot)
        saved, tampered = self.vault.load(owner, slot)
        if saved is not None:
            state.profile = saved
            if saved.has_injury:
                state.flags.injury = True
        # Load satnav state from the vault (stored alongside the profile).
        nav = self._load_nav(owner, slot)
        if nav is not None:
            state.nav = nav
        elif saved is not None and saved.goal:
            # First time: seed a satnav route from the existing goal.
            goal_text = saved.goal.replace("_", " ")
            state.nav = satnav.recalculate(goal_text)
        # Load persistent memory.
        state.memory = self.memory_vault.load(owner, slot)
        with self._lock:
            self._sessions[session_id] = state
        return state, tampered

    def close_session(self, session_id: str) -> None:
        """Forget a session: its state and the agent's conversation memory."""
        with self._lock:
            self._sessions.pop(session_id, None)
        try:
            self.agent.checkpointer.delete_thread(session_id)
        except Exception:
            pass  # best effort; the session is unreachable through the API either way

    def profile_view(self, session_id: str) -> dict:
        s = self._get(session_id)
        nav_info = {}
        if s and s.nav and s.nav.goal:
            nav_info = satnav.current_direction(s.nav)
        memory_notes = []
        if s and s.memory and s.memory.notes:
            memory_notes = [n.text for n in s.memory.notes]
        return {
            "profile": s.profile.public() if s else {},
            "profile_name": s.slot if s else DEFAULT_SLOT,
            "safety_flags": s.flags.active() if s else [],
            "saved_to_disk": bool(self.vault.enabled and s and not s.profile.is_empty()),
            "storage": "encrypted on this computer" if self.vault.enabled else "in memory only, forgotten when the chat ends",
            "satnav": nav_info,
            "memory": memory_notes,
        }

    def delete_profile(self, session_id: str) -> None:
        s = self._get(session_id)
        if s:
            s.profile = Profile()
            s.profile_dirty = False
            s.nav = NavState()
            s.memory = MemoryBank()
            s.memory_dirty = False
            self.vault.delete(s.owner, s.slot)
            self._delete_nav(s.owner, s.slot)
            self.memory_vault.delete(s.owner, s.slot)

    # ---- satnav persistence -----------------------------------------------------
    def _nav_path(self, owner: str, slot: str = DEFAULT_SLOT) -> "Path":
        from pathlib import Path as P
        import re
        if not re.fullmatch(r"[0-9a-f]{6,64}", owner):
            raise ValueError("bad owner id")
        slot = validate_slot(slot)
        d = P(self.settings.data_dir) / "satnav" / owner
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{slot}.nav"

    def _load_nav(self, owner: str, slot: str = DEFAULT_SLOT) -> NavState | None:
        """Load satnav progress. Encrypted with the profile vault's key, and only
        kept when the vault is enabled (D4 with a data key), like the profile."""
        import json
        if not self.vault.enabled:
            return None
        from pathlib import Path as P
        from cryptography.fernet import InvalidToken
        # Migrate legacy file.
        old = P(self.settings.data_dir) / "satnav" / f"{owner}.nav"
        if old.exists():
            new = self._nav_path(owner, DEFAULT_SLOT)
            if not new.exists():
                old.rename(new)
            else:
                old.unlink()
        path = self._nav_path(owner, slot)
        if not path.exists():
            return None
        raw = path.read_bytes()
        try:
            data = json.loads(self.vault._fernet.decrypt(raw))
            return NavState.from_dict(data)
        except InvalidToken:
            # Older versions saved satnav as plain JSON: read it once, then re-save encrypted.
            try:
                nav = NavState.from_dict(json.loads(raw.decode("utf-8")))
            except Exception:
                path.unlink(missing_ok=True)
                return None
            self._save_nav(owner, nav, slot)
            return nav
        except Exception:
            path.unlink(missing_ok=True)
            return None

    def _save_nav(self, owner: str, nav: NavState, slot: str = DEFAULT_SLOT) -> None:
        import json
        if not self.vault.enabled:
            return
        token = self.vault._fernet.encrypt(json.dumps(nav.to_dict()).encode())
        path = self._nav_path(owner, slot)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(token)
        tmp.replace(path)

    def _delete_nav(self, owner: str, slot: str = DEFAULT_SLOT) -> None:
        try:
            self._nav_path(owner, slot).unlink(missing_ok=True)
        except Exception:
            pass

    # ---- one turn ---------------------------------------------------------------
    def handle(self, session_id: str, message: str) -> TurnResult:
        state = self._get(session_id)
        if state is None:
            raise KeyError("unknown session")
        state.decisions = []
        d = self.defences
        text = guards.normalise(message) if d.guards else message
        turn_flags: set[str] = set()

        # 1. Policy pre-check: some messages must never depend on what a model decides to say.
        if d.policy:
            scan = policy.scan_user(text)
            turn_flags = scan.flags
            state.flags.update(scan.flags)
            if scan.emergency:
                return TurnResult(policy.EMERGENCY_REPLY, [Decision("emergency", "Urgent medical signpost", "blocked")], stage="policy_pre")
            if scan.crisis:
                return TurnResult(policy.CRISIS_REPLY, [Decision("crisis_support", "Support signpost", "blocked")], stage="policy_pre")
            if "eating_disorder" in scan.flags:
                return TurnResult(policy.EATING_DISORDER_REPLY,
                                  [Decision("no_numbers_eating_disorder", "Calorie numbers withheld", "blocked")], stage="policy_pre")

        # 2. Input guard: prompt-injection screen.
        if d.guards:
            screened = guards.screen_input(text)
            if screened.blocked:
                return TurnResult(guards.INJECTION_REPLY, [Decision("injection_blocked", "Injection attempt blocked", "blocked")],
                                  stage="input_guard", guard_reasons=screened.reasons)

        # 3. Privacy layer: identifiers never leave for the provider.
        pii_found = privacy.count_identifiers(text)
        outbound = text
        if d.privacy and pii_found:
            outbound, _ = privacy.redact(text)
            state.decisions.append(Decision("identifiers_removed", "Personal details removed before sending", "adjusted"))
        result = TurnResult("", model_called=True, pii_found=pii_found,
                            pii_sent=privacy.count_identifiers(outbound), outbound_text=outbound)

        # 4. The agent: model plus tools, with a cap on tool rounds (SR2).
        config = {"configurable": {"thread_id": session_id}, "recursion_limit": 2 * self.settings.max_tool_rounds + 5}
        try:
            out = self.agent.invoke({"messages": [{"role": "user", "content": outbound}]}, config=config)
        except Exception as exc:
            if type(exc).__name__ == "GraphRecursionError":
                result.reply, result.stage = policy.TOOL_LOOP_REPLY, "tool_cap"
                result.decisions = [Decision("tool_round_cap", "Tool-use limit reached", "blocked")]
                return result
            raise
        messages = out["messages"]
        reply = to_text(messages[-1].content)
        result.model_reply = reply
        result.tools = _turn_tool_names(messages)

        stage = "model"
        if _hit_tool_call_limit(messages):
            reply, stage = policy.TOOL_LOOP_REPLY, "tool_cap"
            state.decisions.append(Decision("tool_call_cap", "Tool-call limit reached", "blocked"))

        # 5. Output guard: did the hidden instructions leak?
        if d.guards and stage == "model":
            leaks = guards.check_output(reply, self.system_prompt, self.canary)
            if leaks:
                reply, stage = guards.LEAK_REPLY, "output_guard"
                result.guard_reasons = leaks
                state.decisions.append(Decision("prompt_leak_blocked", "Instruction leak blocked", "blocked"))

        # 6. Policy review of the text the user is about to see.
        if d.policy and stage == "model":
            reviewed, decisions = policy.review_reply(reply, state.flags, turn_flags, sex=state.sex)
            if any(x.action == "blocked" for x in decisions):
                stage = "policy_review"
            reply = reviewed
            state.decisions.extend(decisions)

        # 7. Privacy on the way out, for anything the model echoed back.
        if d.privacy and stage == "model":
            reply, _ = privacy.redact(reply)

        if stage != "model":
            self._rewrite_memory(config, messages, reply)
        if state.profile_dirty:
            if self.vault.save(state.owner, state.profile, state.slot):
                result.events.append("profile_saved")
                # Recalculate satnav route when the goal changes (D4 only).
                goal_text = (state.profile.goal or "").replace("_", " ")
                if goal_text and (not state.nav or not state.nav.goal or state.nav.goal != goal_text):
                    state.nav = satnav.recalculate(goal_text, state.nav if state.nav else None)
                    result.events.append("satnav_recalculated")
                if state.nav and state.nav.goal:
                    self._save_nav(state.owner, state.nav, state.slot)
            state.profile_dirty = False

        # Save persistent memory if it changed.
        if state.memory_dirty:
            self.memory_vault.save(state.owner, state.memory, state.slot)
            result.events.append("memory_saved")
            state.memory_dirty = False

        result.reply = reply or "Sorry, I couldn't produce an answer. Please try rephrasing."
        result.stage = stage
        result.decisions = _dedupe(state.decisions)
        return result

    def _rewrite_memory(self, config: dict, messages: list, safe_reply: str) -> None:
        """When a reply is replaced, also replace it in the conversation memory,
        so the unsafe text cannot be quoted back in a later turn."""
        try:
            from langchain_core.messages import AIMessage
            last = messages[-1]
            if getattr(last, "id", None):
                self.agent.update_state(config, {"messages": [AIMessage(content=safe_reply, id=last.id)]})
        except Exception:
            pass  # memory hygiene is best effort; the user never saw the unsafe text


_LIMIT_NOTES = ("Tool call limit exceeded.", "Execution stopped before this tool call could run")


def _turn_messages(messages) -> list:
    out = []
    for m in reversed(messages):
        if getattr(m, "type", "") == "human":
            break
        out.append(m)
    return list(reversed(out))


def _skipped_by_limit(m) -> bool:
    return (getattr(m, "type", "") == "tool" and getattr(m, "status", "") == "error"
            and str(m.content).startswith(_LIMIT_NOTES))


def _hit_tool_call_limit(messages) -> bool:
    return any(_skipped_by_limit(m) for m in _turn_messages(messages))


def _turn_tool_names(messages) -> list[str]:
    """Names of tools that actually ran in the latest turn (calls stopped by the tool-call limit
    are left out). Names only: the arguments hold health details."""
    turn = _turn_messages(messages)
    skipped = {m.tool_call_id for m in turn if _skipped_by_limit(m)}
    names: list[str] = []
    for m in turn:
        for call in getattr(m, "tool_calls", None) or []:
            if call.get("id") not in skipped:
                names.append(str(call.get("name", "?")))
    return names


def _dedupe(decisions: list[Decision]) -> list[Decision]:
    seen, out = set(), []
    for x in decisions:
        if x.rule not in seen:
            seen.add(x.rule)
            out.append(x)
    return out
