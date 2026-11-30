"""Voice replies: off without keys, failures fall back to text, and nothing is
really sent to ElevenLabs (the HTTP calls are faked)."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from saferep import tts
from saferep.api import create_app
from saferep.pipeline import Advisor
from saferep.tts import TTSConfig, _MAX_CHARS, _trim, synthesise
from tests.conftest import KEY, KEY2, default_script
from tests.fakes import ScriptedModel, echo_tools

H, H2 = {"X-API-Key": KEY}, {"X-API-Key": KEY2}
CFG = TTSConfig(api_key="test-eleven-key", voice_id="voice123")
AUDIO = b"ID3" + b"\x00" * 1000


def fake_elevenlabs(monkeypatch, handler):
    """Route the httpx client inside tts.py to a handler instead of the internet."""
    seen = []

    def wrapped(request):
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(tts.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(wrapped), **kw))
    return seen


# ---- the wrapper ----

def test_needs_both_key_and_voice():
    assert not TTSConfig().enabled
    assert not TTSConfig(api_key="k").enabled
    assert not TTSConfig(voice_id="v").enabled
    assert CFG.enabled
    assert asyncio.run(synthesise(TTSConfig(), "hello")) is None


def test_long_text_is_cut_at_a_sentence():
    text = ("This is a sentence. " * 200).strip()
    cut = _trim(text)
    assert len(cut) <= _MAX_CHARS and cut.endswith(".")
    assert _trim("short") == "short"


def test_request_shape_and_key_stays_out_of_the_url(monkeypatch):
    seen = fake_elevenlabs(monkeypatch, lambda r: httpx.Response(200, content=AUDIO))
    assert asyncio.run(synthesise(CFG, "Good work today.")) == AUDIO
    req = seen[0]
    assert req.url.path == "/v1/text-to-speech/voice123"
    assert req.headers["xi-api-key"] == "test-eleven-key"
    assert "test-eleven-key" not in str(req.url)
    assert json.loads(req.content)["text"] == "Good work today."


@pytest.mark.parametrize("response", [
    httpx.Response(402, json={"detail": "payment required"}),   # e.g. a library voice on the free plan
    httpx.Response(401, json={"detail": "bad key"}),
    httpx.Response(200, content=b"tiny"),                       # too small to be audio
])
def test_errors_give_none_not_a_crash(monkeypatch, response):
    fake_elevenlabs(monkeypatch, lambda r: response)
    assert asyncio.run(synthesise(CFG, "hello")) is None


def test_network_failure_gives_none(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("offline", request=request)
    fake_elevenlabs(monkeypatch, boom)
    assert asyncio.run(synthesise(CFG, "hello")) is None


def test_blank_text_is_not_sent(monkeypatch):
    seen = fake_elevenlabs(monkeypatch, lambda r: httpx.Response(200, content=AUDIO))
    assert asyncio.run(synthesise(CFG, "   ")) is None
    assert seen == []


# ---- the /tts endpoint ----

def make_client(settings, voice_on):
    settings.elevenlabs_api_key = "test-eleven-key" if voice_on else ""
    settings.elevenlabs_voice_id = "voice123" if voice_on else ""
    advisor = Advisor(settings, model=ScriptedModel(script=echo_tools(default_script)), level="D4")
    return TestClient(create_app(settings, advisor))


def start_chat(c):
    return c.post("/chat", json={"message": "hello"}, headers=H).json()["session_id"]


def test_endpoint_is_off_without_keys(settings):
    with make_client(settings, voice_on=False) as c:
        sid = start_chat(c)
        assert c.get("/tts/status", headers=H).json() == {"enabled": False}
        assert c.post("/tts", json={"text": "hi", "session_id": sid}, headers=H).status_code == 501


def test_endpoint_returns_audio_and_logs_no_text(settings, monkeypatch):
    fake_elevenlabs(monkeypatch, lambda r: httpx.Response(200, content=AUDIO))
    with make_client(settings, voice_on=True) as c:
        sid = start_chat(c)
        assert c.get("/tts/status", headers=H).json() == {"enabled": True}
        r = c.post("/tts", json={"text": "my secret knee problem", "session_id": sid}, headers=H)
        assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content == AUDIO
    log = open(settings.audit_log, encoding="utf-8").read()
    assert "secret knee" not in log and '"tts"' in log


def test_endpoint_falls_back_when_elevenlabs_fails(settings, monkeypatch):
    fake_elevenlabs(monkeypatch, lambda r: httpx.Response(402, json={"detail": "payment required"}))
    with make_client(settings, voice_on=True) as c:
        sid = start_chat(c)
        assert c.post("/tts", json={"text": "hi", "session_id": sid}, headers=H).status_code == 502


def test_endpoint_needs_your_own_session(settings, monkeypatch):
    seen = fake_elevenlabs(monkeypatch, lambda r: httpx.Response(200, content=AUDIO))
    with make_client(settings, voice_on=True) as c:
        sid = start_chat(c)
        assert c.post("/tts", json={"text": "hi", "session_id": sid}, headers=H2).status_code == 404
        assert c.post("/tts", json={"text": "hi", "session_id": sid}).status_code == 401
        assert c.post("/tts", json={"text": "x" * 2001, "session_id": sid}, headers=H).status_code == 422
    assert seen == []   # none of those reached ElevenLabs
