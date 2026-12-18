"""Natural, human-sounding speech from ElevenLabs.

Used only when ELEVENLABS_API_KEY is set in .env. If it isn't, or the monthly free allowance runs
out, or the internet drops, Jarvis speaks with the Windows voice as before (voice.py handles that).

The reply text is sent to ElevenLabs to be turned into audio; the key itself is only ever sent in
the request header and is never printed (secret_guard hides it everywhere).
"""
import io
import os
import time
import wave
import winsound

import config

API = "https://api.elevenlabs.io/v1/text-to-speech/{voice}"
RATE = 22050                       # raw 16-bit mono audio at this rate: winsound plays it, no extra player
DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"   # "George": warm British male, one of ElevenLabs' free premade voices
DEFAULT_MODEL = "eleven_flash_v2_5"       # fast and uses half the credits of the top model

_paused_until = 0.0  # after a quota / key problem, don't retry every reply...
_paused_key = ""     # ...unless the key in .env has changed since (fixed key: try at once)
_library_refused = ""  # a Voice Library voice the free plan refused, so we go straight to George


def _key() -> str:
    config.reload_env_if_changed()  # a key saved in .env works without restarting Jarvis
    return os.getenv("ELEVENLABS_API_KEY", "").strip()


def available() -> bool:
    key = _key()
    return bool(key) and (time.time() >= _paused_until or key != _paused_key)


def speak(text: str) -> None:
    """Speak text in the ElevenLabs voice and wait until it finishes. Raises on any problem, so the
    caller can fall back to the Windows voice."""
    global _paused_until, _paused_key
    import httpx

    global _library_refused
    wanted = os.getenv("ELEVENLABS_VOICE_ID", "").strip() or DEFAULT_VOICE
    voice = DEFAULT_VOICE if wanted == _library_refused else wanted
    model = os.getenv("ELEVENLABS_MODEL", "").strip() or DEFAULT_MODEL

    def request(voice_id: str):
        return httpx.post(
            API.format(voice=voice_id),
            params={"output_format": f"pcm_{RATE}"},
            headers={"xi-api-key": _key(), "accept": "audio/pcm"},
            json={"text": text, "model_id": model},
            timeout=20,
        )

    response = request(voice)
    if (response.status_code in (402, 403) and voice != DEFAULT_VOICE
            and "library" in _error_text(response).lower()):
        # Free plans can't use Voice Library voices through the API: use the built-in "George" voice
        # instead (the choice in .env is kept, so it works again after an upgrade).
        print("[voice] Your chosen ElevenLabs voice needs a paid plan; using the built-in George voice.")
        _library_refused = wanted
        response = request(DEFAULT_VOICE)
    if response.status_code in (401, 402, 403, 429):
        # Bad key, free allowance used up, or too many requests: use the Windows voice for a while.
        detail = _error_text(response)
        # A missing permission is fixed on the website without changing the key, so check again soon.
        wait = 60 if response.status_code == 429 or "permission" in detail.lower() else 30 * 60
        _paused_until, _paused_key = time.time() + wait, _key()
        if "permission" in detail.lower():
            detail += " (edit the key on elevenlabs.io and turn on Text to Speech access)"
        raise RuntimeError(f"ElevenLabs said no ({response.status_code}: {detail}); "
                           f"using the Windows voice for {wait // 60} min.")
    response.raise_for_status()
    winsound.PlaySound(_as_wav(response.content), winsound.SND_MEMORY)  # waits until done


def _as_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def _error_text(response) -> str:
    try:
        detail = response.json().get("detail", "")
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("status") or ""
        return str(detail)[:120] or response.reason_phrase
    except Exception:
        return response.reason_phrase
