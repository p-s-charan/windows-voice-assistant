"""Microphone helpers shared by voice commands and the wake word.

- Which microphone to use: the Windows default, or MIC_DEVICE in .env (part of its name, for
  example MIC_DEVICE=Rockerz to use a Bluetooth headset).
- Spotting a microphone that sends silence (muted with the laptop's mic key, or blocked by another
  app), so Jarvis can say so instead of quietly hearing nothing.
- Making a quiet recording louder before it is transcribed.
"""
import audioop
import os

import config

SILENT_PEAK = 25      # loudest chunk below this = the mic is sending (almost) nothing
MUTED_HINT = ("Your microphone isn't picking up any sound. It may be muted: press the mic mute key "
              "(F4 on most Lenovo laptops), or check Settings > System > Sound > Input.")

_cached: tuple[str, int | None] | None = None


def device_index() -> int | None:
    """PyAudio index of the microphone to use; None means the Windows default."""
    global _cached
    config.reload_env_if_changed()
    wanted = os.getenv("MIC_DEVICE", "").strip()
    if not wanted:
        return None
    if _cached and _cached[0] == wanted:
        return _cached[1]
    import pyaudio
    pa = pyaudio.PyAudio()
    index = None
    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            # MME (host API 0) devices are the most reliable to open from Python.
            if info["maxInputChannels"] > 0 and info["hostApi"] == 0 and wanted.lower() in info["name"].lower():
                index = i
                break
    finally:
        pa.terminate()
    if index is None:
        print(f'[mic] No microphone named like "{wanted}" (MIC_DEVICE); using the Windows default.')
    _cached = (wanted, index)
    return index


def louder(raw: bytes, width: int = 2) -> bytes:
    """Raise a quiet recording to a normal level so Whisper hears soft voices clearly."""
    try:
        peak = audioop.max(raw, width)
    except Exception:
        return raw
    if SILENT_PEAK <= peak < 8000:
        return audioop.mul(raw, width, min(10.0, 14000 / peak))
    return raw
