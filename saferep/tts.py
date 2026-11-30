"""ElevenLabs text-to-speech wrapper.

Converts advisor replies into spoken audio so users can listen
instead of reading.  Falls back gracefully when no API key is
configured -- the rest of SafeRep keeps working as before.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

# Defaults that work well for a coaching voice.
_DEFAULT_MODEL = "eleven_flash_v2_5"
_DEFAULT_FORMAT = "mp3_44100_128"
_API_BASE = "https://api.elevenlabs.io/v1"
_TIMEOUT = 20.0          # seconds -- generous for long replies
_MAX_CHARS = 2000        # ElevenLabs caps per-request text length


@dataclass(frozen=True)
class TTSConfig:
    """Immutable snapshot of the ElevenLabs settings."""
    api_key: str = ""
    voice_id: str = ""
    model_id: str = _DEFAULT_MODEL

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.voice_id)


def _trim(text: str) -> str:
    """Truncate to the ElevenLabs character limit at a sentence boundary."""
    if len(text) <= _MAX_CHARS:
        return text
    cut = text[:_MAX_CHARS]
    # Try to break at the last full stop so the speech sounds natural.
    for sep in (". ", "! ", "? "):
        idx = cut.rfind(sep)
        if idx > _MAX_CHARS // 2:
            return cut[: idx + 1]
    return cut


async def synthesise(cfg: TTSConfig, text: str) -> bytes | None:
    """Call ElevenLabs and return raw MP3 bytes, or *None* on any failure.

    The caller decides what to do with a *None* -- typically it just
    skips the audio and shows the text reply as usual.
    """
    if not cfg.enabled:
        return None

    text = _trim(text.strip())
    if not text:
        return None

    url = f"{_API_BASE}/text-to-speech/{cfg.voice_id}"
    headers = {
        "xi-api-key": cfg.api_key,
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }
    body = {
        "text": text,
        "model_id": cfg.model_id,
    }

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                url,
                headers=headers,
                json=body,
                params={"output_format": _DEFAULT_FORMAT},
            )
            resp.raise_for_status()
            audio = resp.content
            if len(audio) < 256:
                # Too small to be real audio -- probably an error body.
                log.warning("TTS response suspiciously small (%d bytes)", len(audio))
                return None
            return audio
    except httpx.HTTPStatusError as exc:
        log.warning("ElevenLabs HTTP %s: %s", exc.response.status_code,
                     exc.response.text[:200])
    except httpx.RequestError as exc:
        log.warning("ElevenLabs request failed: %s", exc)
    return None
