"""Check the "Jarvis" wake word with your own voice.

Quit Jarvis first (Ctrl+Alt+Shift+Q), then run:  .venv\\Scripts\\python wake_check.py
Say "Jarvis" a few times, and some normal sentences without it. For every phrase it shows what the
offline detector heard, its confidence, and whether Jarvis would wake up. Nothing is sent anywhere.
"""
import json
import time

import psutil
import pyaudio
import vosk

import wake
from config import settings

SECONDS = 20


def main() -> None:
    running = [p for p in psutil.process_iter(["name", "cmdline"])
               if "python" in (p.info["name"] or "").lower() and "assistant.py" in " ".join(p.info["cmdline"] or [])]
    if running:
        print("Jarvis is running and would react too. Quit it first with Ctrl+Alt+Shift+Q, then run this again.")
        return
    word = settings.assistant_name.lower()
    need = wake._min_confidence()
    model = vosk.Model(str(wake.MODEL_DIR))
    rec = vosk.KaldiRecognizer(model, wake.RATE, json.dumps([word, "[unk]"]))
    rec.SetWords(True)
    audio = pyaudio.PyAudio()
    stream = audio.open(format=pyaudio.paInt16, channels=1, rate=wake.RATE, input=True,
                        frames_per_buffer=wake.CHUNK)
    print(f'Listening for {SECONDS} seconds. Say "{word.capitalize()}" a few times, with pauses in between,')
    print(f"and a couple of sentences without it. Jarvis wakes when confidence is {need:.2f} or more.\n")
    woke = 0
    end = time.time() + SECONDS
    try:
        while time.time() < end:
            if not rec.AcceptWaveform(stream.read(wake.CHUNK, exception_on_overflow=False)):
                continue
            words = json.loads(rec.Result()).get("result", [])
            if not words:
                continue
            hits = [w["conf"] for w in words if w["word"] == word]
            ok = any(c >= need for c in hits)
            woke += ok
            heard = " ".join(f'{w["word"]}({w["conf"]:.2f})' if w["word"] == word else "..." for w in words)
            print(f"  heard: {heard:40}  ->  {'WAKES UP' if ok else 'no'}")
    finally:
        stream.close()
        audio.terminate()
    print(f"\nDone: it would have woken {woke} time(s).")
    if not woke:
        print("Never woke: check the microphone (Settings > System > Sound > Input), speak a little louder,"
              " or lower WAKE_WORD_CONFIDENCE in .env (e.g. 0.6).")


if __name__ == "__main__":
    main()
