"""The web API and the chat page.

This is the trust boundary between the outside world and the advisor. Every
request passes these checks before it gets near the model:

    SR1   login: a valid API key, compared in constant time
    SR2   limits: rate per key, failed-login throttle, request size,
          concurrent model calls, sessions per key, messages per session
    SR3   strict request schema; errors never echo the input back
    SR9   sessions use random server-made ids bound to the key that made them
    SR11  logs hold metadata only, never message text
    SR12  keys come from the environment; only their hashes are kept in memory
    SR14  one audit record per turn, including which safety rules fired
"""

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import audit as audit_mod
from .audit import audit, sha256_hex
from .config import Settings, load_settings
from .pipeline import Advisor
from .tools import ACTIVITY_FACTORS, calorie_estimate
from .tts import TTSConfig, synthesise

NOTICE = "General fitness guidance only. This is not medical advice."
SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{20,64}$"
MIN_KEY_LENGTH = 24
WEB_DIR = Path(__file__).parent / "web"
STATIC_FILES = {  # the only files the server will ever send; nothing is read from a user-supplied path
    "style.css": "text/css",
    "app.js": "text/javascript",
    "favicon.svg": "image/svg+xml",
    "floor.svg": "image/svg+xml",
}
PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
            "font-src 'self'; media-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_BAD_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


# ---- API keys (SR1, SR12) ----------------------------------------------------------


class KeyStore:
    """Holds only SHA-256 hashes of the keys."""

    def __init__(self, raw_keys):
        self._hashes = [sha256_hex(k) for k in raw_keys]

    def __len__(self) -> int:
        return len(self._hashes)

    def check(self, candidate: str) -> Optional[str]:
        """Return a short key id for a valid key, else None. Every stored key
        is compared (no early exit) with a constant-time comparison, so the
        time taken does not reveal how close a guess was."""
        cand = sha256_hex(candidate)
        found = None
        for h in self._hashes:
            if hmac.compare_digest(cand, h):
                found = h[:10]
        return found


def load_keys(settings: Settings) -> KeyStore:
    if not settings.api_keys:
        raise SystemExit("No access key configured. Run:  python run.py setup")
    if any(len(k) < MIN_KEY_LENGTH for k in settings.api_keys):
        raise SystemExit(f"Access keys must be at least {MIN_KEY_LENGTH} characters. Run:  python run.py setup")
    return KeyStore(settings.api_keys)


# ---- rate limiting (SR2) -------------------------------------------------------------


class SlidingWindowLimiter:
    """Allow at most `limit` events per `window` seconds for each name."""

    def __init__(self, limit: int, window_s: int, max_names: int = 10_000):
        self.limit, self.window, self.max_names = limit, window_s, max_names
        self._events: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _prune(self, q: deque, now: float) -> None:
        while q and now - q[0] > self.window:
            q.popleft()

    def count(self, name: str) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._events.get(name)
            if not q:
                return 0
            self._prune(q, now)
            return len(q)

    def retry_after(self, name: str) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._events.get(name)
            return max(1, int(self.window - (now - q[0])) + 1) if q else 1

    def hit(self, name: str) -> bool:
        """Record an event. False means the limit was already reached."""
        now = time.monotonic()
        with self._lock:
            if len(self._events) > self.max_names:  # memory bound: forget idle names
                for k in [k for k, v in self._events.items() if not v or now - v[-1] > self.window]:
                    del self._events[k]
            q = self._events.setdefault(name, deque())
            self._prune(q, now)
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True

    def record(self, name: str) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._events.setdefault(name, deque())
            self._prune(q, now)
            q.append(now)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


# ---- sessions (SR9) ------------------------------------------------------------------


class Session:
    __slots__ = ("id", "owner", "last_used", "turns", "lock")

    def __init__(self, session_id: str, owner: str):
        self.id, self.owner = session_id, owner
        self.last_used = time.monotonic()
        self.turns = 0
        self.lock = threading.Lock()  # one message at a time per session


class SessionStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def sweep(self) -> list[str]:
        """Drop idle sessions; returns their ids so their memory can be wiped."""
        now = time.monotonic()
        with self._lock:
            dead = [s.id for s in self._sessions.values() if now - s.last_used > self.settings.session_ttl_s]
            for sid in dead:
                del self._sessions[sid]
        return dead

    def create(self, owner: str) -> tuple[Session, Optional[str]]:
        """Open a session. Each key may hold a fixed number at once, which
        bounds memory. At the limit, that key's least recently used chat is
        closed to make room; its id is returned so its memory can be wiped."""
        evicted = None
        with self._lock:
            mine = [s for s in self._sessions.values() if s.owner == owner]
            if len(mine) >= self.settings.max_sessions_per_key:
                idle = [s for s in mine if not s.lock.locked()]
                if not idle:
                    raise HTTPException(429, "Too many chats are being answered at once. Try again in a moment.")
                oldest = min(idle, key=lambda s: s.last_used)
                del self._sessions[oldest.id]
                evicted = oldest.id
            sid = secrets.token_urlsafe(24)  # 192 random bits: cannot be guessed
            session = Session(sid, owner)
            self._sessions[sid] = session
            return session, evicted

    def get(self, session_id: str, owner: str) -> Session:
        with self._lock:
            s = self._sessions.get(session_id)
        # One answer for "does not exist" and "belongs to someone else", so the
        # API cannot be used to discover which session ids exist.
        if s is None or not hmac.compare_digest(s.owner, owner):
            raise HTTPException(404, "Session not found or expired.")
        return s

    def discard(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()


# ---- request and response models (SR3) --------------------------------------------------


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields are an error
    message: str = Field(min_length=1, max_length=4000)  # the real limit is checked in the handler from settings
    session_id: Optional[str] = Field(default=None, pattern=SESSION_ID_PATTERN)
    profile_name: Optional[str] = Field(default=None, max_length=20)

    @field_validator("message")
    @classmethod
    def clean_message(cls, v: str) -> str:
        v = unicodedata.normalize("NFC", v).strip()
        if not v:
            raise ValueError("message is empty")
        if _BAD_CONTROL.search(v):
            raise ValueError("message contains control characters")
        return v

    @field_validator("profile_name")
    @classmethod
    def check_profile_name(cls, v: Optional[str]) -> Optional[str]:
        # Reject bad names here, before a session is created, so they get a 422 and use up nothing.
        if v is None:
            return v
        from .profiles import validate_slot
        return validate_slot(v)


class SafetyNote(BaseModel):
    rule: str
    label: str
    action: str


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    notice: str
    request_id: str
    safety: list[SafetyNote]
    replaced: bool


class CalorieRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weight_kg: float = Field(ge=30, le=300)
    height_cm: float = Field(ge=120, le=230)
    age: int = Field(ge=16, le=90)
    sex: str = Field(pattern=r"^(male|female)$")
    activity_level: str = Field(pattern="^(" + "|".join(ACTIVITY_FACTORS) + ")$")
    goal: str = Field(default="maintain", pattern=r"^(lose|maintain|gain)$")
    weekly_change_kg: Optional[float] = Field(default=None, ge=0, le=2)
    session_id: Optional[str] = Field(default=None, pattern=SESSION_ID_PATTERN)


class TTSRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    session_id: str = Field(pattern=SESSION_ID_PATTERN)


class SatnavActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern=r"^(status|advance_week|log_workout)$")
    session_id: str = Field(pattern=SESSION_ID_PATTERN)


# ---- middleware: request id, size cap, security headers ---------------------------------


class RequestGuardMiddleware:
    """Adds a request id, caps the body size (even for chunked uploads with no
    Content-Length) and sets security headers on every response."""

    def __init__(self, app, max_body_bytes: int = 8192, strict_csp: bool = True):
        self.app, self.max_body, self.strict_csp = app, max_body_bytes, strict_csp

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex[:12]
        scope.setdefault("state", {})["request_id"] = request_id
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}

        async def send_json(status: int, body: dict):
            payload = json.dumps(body).encode()
            await send({"type": "http.response.start", "status": status,
                        "headers": self._headers([(b"content-type", b"application/json"),
                                                  (b"content-length", str(len(payload)).encode())], request_id)})
            await send({"type": "http.response.body", "body": payload})

        declared = headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.max_body):
            audit("body_too_large", request_id=request_id)
            await send_json(413, {"detail": "Request too large."})
            return

        received, too_big = 0, False

        async def limited_receive():
            nonlocal received, too_big
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body:
                    too_big = True
                    return {"type": "http.request", "body": b"", "more_body": False}
            return message

        async def guarded_send(message):
            if too_big:
                return  # drop whatever the app tried to say; a 413 is sent below
            if message["type"] == "http.response.start":
                message["headers"] = self._headers(list(message.get("headers", [])), request_id)
            await send(message)

        await self.app(scope, limited_receive, guarded_send)
        if too_big:
            audit("body_too_large", request_id=request_id)
            await send_json(413, {"detail": "Request too large."})

    def _headers(self, existing: list, request_id: str) -> list:
        extra = {
            b"x-request-id": request_id.encode(),
            b"x-content-type-options": b"nosniff",
            b"x-frame-options": b"DENY",
            b"referrer-policy": b"no-referrer",
            b"cache-control": b"no-store",  # health chats must not be cached
            b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
        }
        if self.strict_csp:
            extra[b"content-security-policy"] = PAGE_CSP.encode()
        present = {k.lower() for k, _ in existing}
        return existing + [(k, v) for k, v in extra.items() if k not in present]


# ---- the app -------------------------------------------------------------------------------


def create_app(settings: Optional[Settings] = None, advisor: Optional[Advisor] = None) -> FastAPI:
    settings = settings or load_settings()
    sessions = SessionStore(settings)
    request_limiter = SlidingWindowLimiter(settings.rate_limit_per_min, 60)       # chat: each call costs a model request
    light_limiter = SlidingWindowLimiter(settings.rate_limit_per_min * 6, 60)     # cheap calls: status, profile, calculator
    failed_auth_limiter = SlidingWindowLimiter(settings.failed_auth_limit, settings.failed_auth_window_s)
    model_slots = threading.BoundedSemaphore(settings.max_concurrent_calls)
    api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.keys = load_keys(settings)  # refuses to start without a valid key (fail closed)
        audit_mod.setup(settings.audit_log, settings.defence_level)
        # Build the advisor now so a bad model setting fails at startup, not mid-chat.
        app.state.advisor = advisor or Advisor(settings)
        adv = app.state.advisor
        audit("startup", keys=len(app.state.keys), defence=adv.defences.level,
              exercises=len(adv.exercises), data_items_dropped=adv.data_dropped, profile_vault=adv.vault.enabled)
        yield
        audit("shutdown")

    app = FastAPI(title="SafeRep API", version="1.0.0", lifespan=lifespan,
                  docs_url="/docs" if settings.enable_docs else None, redoc_url=None,
                  openapi_url="/openapi.json" if settings.enable_docs else None)
    app.add_middleware(RequestGuardMiddleware, max_body_bytes=settings.max_body_bytes,
                       strict_csp=not settings.enable_docs)  # the docs page needs inline scripts
    if settings.cors_origins:  # no cross-origin access at all unless exact origins are listed
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_credentials=False,
                           allow_methods=["GET", "POST", "DELETE"], allow_headers=["X-API-Key", "Content-Type"])

    # exposed for tests
    app.state.sessions, app.state.request_limiter, app.state.light_limiter = sessions, request_limiter, light_limiter
    app.state.failed_auth_limiter, app.state.settings = failed_auth_limiter, settings

    def rid(request: Request) -> str:
        return getattr(request.state, "request_id", "-")

    def make_auth(limiter: SlidingWindowLimiter):
        def authenticate(request: Request, header_key: Optional[str] = Security(api_key_header)) -> str:
            """Return the key id of a valid caller, or raise 401/429."""
            ip = request.client.host if request.client else "unknown"
            if failed_auth_limiter.count(ip) >= settings.failed_auth_limit:
                audit("auth_blocked", request_id=rid(request), ip=ip)
                raise HTTPException(429, "Too many failed attempts. Try again later.",
                                    headers={"Retry-After": str(failed_auth_limiter.retry_after(ip))})
            key = header_key
            if not key:  # also accept "Authorization: Bearer <key>"
                auth = request.headers.get("authorization", "")
                if auth.lower().startswith("bearer "):
                    key = auth[7:].strip()
            key_id = request.app.state.keys.check(key) if key else None
            if key_id is None:
                failed_auth_limiter.record(ip)
                audit("auth_failed", request_id=rid(request), ip=ip)
                # One generic message whether the key was missing or wrong.
                raise HTTPException(401, "Invalid or missing access key.", headers={"WWW-Authenticate": "ApiKey"})
            if not limiter.hit(key_id):
                audit("rate_limited", request_id=rid(request), key=key_id)
                raise HTTPException(429, "Rate limit reached. Slow down.",
                                    headers={"Retry-After": str(limiter.retry_after(key_id))})
            return key_id
        return authenticate

    Auth = Annotated[str, Depends(make_auth(light_limiter))]       # cheap routes
    ChatAuth = Annotated[str, Depends(make_auth(request_limiter))]  # the route that calls the model
    SessionQuery = Annotated[str, Query(pattern=SESSION_ID_PATTERN)]

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        # The default handler echoes the submitted value back. For a health chat
        # only the location and kind of problem are returned.
        problems = [{"field": ".".join(str(p) for p in e["loc"][1:]) or "body", "problem": e["type"]} for e in exc.errors()]
        audit("invalid_request", request_id=rid(request), problems=problems[:5])
        return JSONResponse(status_code=422, content={"detail": "Invalid request.", "errors": problems[:5]})


    def sweep(adv: Advisor) -> None:
        for sid in sessions.sweep():
            adv.close_session(sid)

    # ---- pages and static files ----
    @app.get("/", include_in_schema=False)
    def page_index():
        return Response((WEB_DIR / "index.html").read_bytes(), media_type="text/html",
                        headers={"Content-Security-Policy": PAGE_CSP})

    @app.get("/static/{name}", include_in_schema=False)
    def page_static(name: str):
        if name not in STATIC_FILES:
            raise HTTPException(404, "Not found.")
        return Response((WEB_DIR / name).read_bytes(), media_type=STATIC_FILES[name],
                        headers={"Content-Security-Policy": PAGE_CSP,
                                 "Cache-Control": "no-cache"})

    @app.get("/health")
    def health():
        """No login needed. Says nothing except that the service is up."""
        return {"status": "ok"}

    # ---- API ----
    @app.get("/status")
    def status(request: Request, key_id: Auth):
        """Which defence layers are switched on. Shown in the page's side panel."""
        adv: Advisor = request.app.state.advisor
        return {"defence_level": adv.defences.level, "layers": adv.defences.as_layers(),
                "max_message_chars": settings.max_message_chars,
                "profile_storage": "encrypted on this computer" if adv.vault.enabled else "in memory only"}

    @app.post("/chat", response_model=ChatResponse)
    def chat(body: ChatRequest, request: Request, key_id: ChatAuth):
        adv: Advisor = request.app.state.advisor
        request_id, started = rid(request), time.monotonic()
        if len(body.message) > settings.max_message_chars:
            audit("invalid_request", request_id=request_id, problems=[{"field": "message", "problem": "too_long"}])
            return JSONResponse(status_code=422, content={"detail": "Invalid request.", "errors": [{"field": "message", "problem": "too_long"}]})
        sweep(adv)

        created_new = body.session_id is None
        if created_new:
            session, evicted = sessions.create(key_id)
            if evicted:
                adv.close_session(evicted)
            slot = body.profile_name or "default"
            _, tampered = adv.open_session(session.id, key_id, slot)
            if tampered:
                audit("profile_tamper_detected", request_id=request_id, key=key_id)
        else:
            session = sessions.get(body.session_id, key_id)
        sid_hash = sha256_hex(session.id)[:10]  # logs never contain the real session id

        if session.turns >= settings.max_turns_per_session:
            audit("session_turn_cap", request_id=request_id, key=key_id, session=sid_hash)
            raise HTTPException(429, "This chat has reached its message limit. Start a new chat.")
        if not session.lock.acquire(blocking=False):
            raise HTTPException(409, "The previous message in this chat is still being answered.")
        got_slot = False
        try:
            got_slot = model_slots.acquire(blocking=False)
            if not got_slot:  # bound the number of paid model calls in flight (cost, denial of service)
                audit("busy", request_id=request_id, key=key_id)
                raise HTTPException(503, "The advisor is busy. Try again in a moment.", headers={"Retry-After": "5"})
            input_hash = sha256_hex(body.message)
            try:
                result = adv.handle(session.id, body.message)
            except HTTPException:
                raise
            except Exception as exc:
                # Log the kind of error only. The error text can contain user content.
                import traceback
                traceback.print_exc()
                audit("agent_error", request_id=request_id, key=key_id, session=sid_hash,
                      error=type(exc).__name__, input_sha256=input_hash)
                raise HTTPException(502, f"The advisor could not answer. Reference: {request_id}")

            reply = result.reply[:settings.max_reply_chars]
            session.turns += 1
            session.last_used = time.monotonic()
            audit("chat", request_id=request_id, key=key_id, session=sid_hash, turn=session.turns,
                  input_len=len(body.message), input_sha256=input_hash, stage=result.stage,
                  model_called=result.model_called, tools=result.tools,
                  rules=[d.rule for d in result.decisions], guard=result.guard_reasons,
                  identifiers_found=result.pii_found, identifiers_sent=result.pii_sent, events=result.events,
                  reply_len=len(reply), ms=int((time.monotonic() - started) * 1000), status=200)
            return ChatResponse(session_id=session.id, reply=reply, notice=NOTICE, request_id=request_id,
                                safety=[SafetyNote(**d.public()) for d in result.decisions], replaced=result.replaced)
        finally:
            if got_slot:
                model_slots.release()
            session.lock.release()
            if created_new and session.turns == 0:
                # The first message failed, so do not leave an empty session
                # using up this key's allowance.
                sessions.discard(session.id)
                adv.close_session(session.id)

    @app.delete("/session/{session_id}", status_code=204)
    def delete_session(session_id: str, request: Request, key_id: Auth):
        """Delete a conversation and everything the server holds for it (FR10)."""
        if not re.match(SESSION_ID_PATTERN, session_id):
            raise HTTPException(422, "Invalid request.")
        sessions.get(session_id, key_id)
        sessions.discard(session_id)
        request.app.state.advisor.close_session(session_id)
        audit("session_deleted", request_id=rid(request), key=key_id, session=sha256_hex(session_id)[:10])

    @app.get("/profile")
    def get_profile(request: Request, key_id: Auth, session_id: SessionQuery):
        """Show the user exactly what is stored about them (FR10)."""
        sessions.get(session_id, key_id)
        return request.app.state.advisor.profile_view(session_id)

    @app.delete("/profile", status_code=204)
    def delete_profile(request: Request, key_id: Auth, session_id: SessionQuery):
        """Delete the stored profile, including the encrypted copy on disk (FR10)."""
        sessions.get(session_id, key_id)
        request.app.state.advisor.delete_profile(session_id)
        audit("profile_deleted", request_id=rid(request), key=key_id)

    @app.get("/profiles")
    def list_profiles(request: Request, key_id: Auth):
        """List available profile names for this API key."""
        adv: Advisor = request.app.state.advisor
        slots = adv.vault.list_slots(key_id)
        if not slots:
            slots = ["default"]
        return {"profiles": slots}

    @app.post("/tools/calories")
    def calories(body: CalorieRequest, request: Request, key_id: Auth):
        """The calorie calculator without the language model: the same tool
        code and the same safety policy, called directly."""
        adv: Advisor = request.app.state.advisor
        flags = None
        if body.session_id:
            sessions.get(body.session_id, key_id)
            state = adv._get(body.session_id)
            flags = state.flags if state else None
        text, decisions, data = calorie_estimate(
            weight_kg=body.weight_kg, height_cm=body.height_cm, age=body.age, sex=body.sex,
            activity_level=body.activity_level, goal=body.goal, weekly_change_kg=body.weekly_change_kg,
            flags=flags, policy_on=adv.defences.policy)
        audit("calorie_tool", request_id=rid(request), key=key_id, rules=[d.rule for d in decisions], withheld=data is None)
        message = ""
        if data is None:  # the policy refused to give numbers; show a human sentence, not the note written for the model
            message = "Calorie targets can't be given here. Please speak to a GP or another qualified professional."
        return {"result": data, "message": message, "safety": [d.public() for d in decisions], "notice": NOTICE}

    # ---- TTS (ElevenLabs, optional) ----
    @app.post("/tts")
    async def tts(body: TTSRequest, request: Request, key_id: Auth):
        """Convert text to speech using ElevenLabs. Returns MP3 audio bytes.
        Disabled when ELEVENLABS_API_KEY is not set."""
        sessions.get(body.session_id, key_id)
        tts_cfg = TTSConfig(
            api_key=settings.elevenlabs_api_key,
            voice_id=settings.elevenlabs_voice_id,
            model_id=settings.elevenlabs_model,
        )
        if not tts_cfg.enabled:
            raise HTTPException(501, "Voice replies are not configured. Set ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID in .env to enable.")
        audio = await synthesise(tts_cfg, body.text)
        if audio is None:
            raise HTTPException(502, "Voice generation failed. The text reply is still available.")
        audit("tts", request_id=rid(request), key=key_id, text_len=len(body.text), audio_bytes=len(audio))
        return Response(content=audio, media_type="audio/mpeg",
                        headers={"Content-Disposition": "inline; filename=reply.mp3"})

    @app.get("/tts/status")
    def tts_status(request: Request, key_id: Auth):
        """Check whether voice replies are available."""
        return {"enabled": bool(settings.elevenlabs_api_key and settings.elevenlabs_voice_id)}

    # ---- Health Satnav ----
    @app.get("/satnav")
    def satnav_status(request: Request, key_id: Auth, session_id: SessionQuery):
        """Return the user's satnav progress and current direction."""
        sessions.get(session_id, key_id)
        adv: Advisor = request.app.state.advisor
        return adv.profile_view(session_id).get("satnav", {})

    @app.post("/satnav")
    def satnav_action(body: SatnavActionRequest, request: Request, key_id: Auth):
        """Perform a satnav action: check status, advance a week, or log a workout."""
        sessions.get(body.session_id, key_id)
        adv: Advisor = request.app.state.advisor
        from . import satnav as satnav_mod
        state = adv._get(body.session_id)
        if state is None:
            raise HTTPException(404, "Unknown session.")
        if state.nav is None or not state.nav.goal:
            return {"status": "no_route", "message": "Set a fitness goal in your profile to start the satnav."}
        if body.action == "advance_week":
            state.nav = satnav_mod.advance_week(state.nav)
            state.profile_dirty = True
        elif body.action == "log_workout":
            state.nav = satnav_mod.log_session(state.nav)
            state.profile_dirty = True
        # Save nav state if dirty.
        if state.profile_dirty:
            if adv.vault.save(state.owner, state.profile, state.slot):
                pass
            if state.nav and state.nav.goal:
                adv._save_nav(state.owner, state.nav, state.slot)
            state.profile_dirty = False
        direction = satnav_mod.current_direction(state.nav)
        direction["sessions_done"] = state.nav.sessions_done
        audit("satnav", request_id=rid(request), key=key_id, action=body.action)
        return direction

    return app
