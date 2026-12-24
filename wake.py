"""Feature: say "Jarvis" to start voice input.

A background thread listens to the microphone with Vosk, an offline speech recogniser that only
knows the word "jarvis" (everything else is "[unk]"). Nothing is sent anywhere while it waits: audio
only leaves the laptop (to Groq Whisper) after the wake word is heard.

    "Jarvis" ... (beep) "play Believer"     -> listens for the command after the beep
    "Jarvis, play Believer"                 -> the same sentence is transcribed, minus "Jarvis"

The listener closes the microphone while Jarvis is busy (listening, thinking or speaking), so it never
triggers on its own voice and never competes with the mic button.
"""
import audioop
import collections
import json
import os
import threading
import time
from pathlib import Path
from typing import Callable

import pyaudio
import vosk

import config
import mic
import mic_switch

vosk.SetLogLevel(-1)  # keep the console quiet

RATE = 16000
CHUNK = 4000  # 0.25 s of audio per read
MODEL_DIR = Path(__file__).resolve().parent / "models" / "vosk-model-small-en-us-0.15"
MAX_UTTERANCE_SECONDS = 8
SILENT_WARN_CHUNKS = 40  # 10 s of a dead-silent mic -> warn that it may be muted


def enabled() -> bool:
    config.reload_env_if_changed()
    return os.getenv("WAKE_WORD_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def _min_confidence() -> float:
    try:
        return float(os.getenv("WAKE_WORD_CONFIDENCE", "0.75"))
    except ValueError:
        return 0.75


class WakeWordListener:
    def __init__(self, word: str, on_wake: Callable[[bytes | None, float], None]):
        """on_wake(audio, ambient_rms): audio is the 16 kHz utterance, wake word included, so the
        caller can double-check that the name was really said."""
        self.word = word.lower().strip()
        self.on_wake = on_wake
        self._pause_count = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.ambient_rms = 40.0  # refined from the quiet moments as it listens
        self.ready = threading.Event()
        self.error = ""
        self.released = threading.Event()  # set while this listener has the microphone closed
        self.released.set()
        self.last_confidence = 0.0          # how sure Vosk was about the last "Jarvis"
        self.last_starts = False            # ...and whether it was the first word said
        self.mic_silent = False             # True while the mic sends only silence (muted?)
        self._silent_chunks = 0

    # ---- pausing while Jarvis is busy -------------------------------------------------------
    def pause(self) -> None:
        with self._lock:
            self._pause_count += 1

    def wait_released(self, timeout: float = 1.0) -> None:
        """After pause(): wait until the wake listener has really closed the mic, so a voice command
        never starts recording while the two are fighting over it."""
        self.released.wait(timeout)

    def resume(self) -> None:
        with self._lock:
            self._pause_count = max(0, self._pause_count - 1)

    @property
    def paused(self) -> bool:
        # The microphone switch (Ctrl+Alt+Shift+M / tray icon) counts as a pause: the mic is closed.
        return self._pause_count > 0 or not mic_switch.is_on()

    def stop(self) -> None:
        self._stop.set()

    def start(self) -> None:
        threading.Thread(target=self._run, name="wake-word", daemon=True).start()

    # ---- the listening loop -----------------------------------------------------------------
    def _run(self) -> None:
        try:
            if not MODEL_DIR.exists():
                raise FileNotFoundError(f"Wake-word model missing: {MODEL_DIR}")
            model = vosk.Model(str(MODEL_DIR))
        except Exception as e:
            self.error = f"Wake word is off: {e}"
            print(f"[wake] {self.error}")
            self.ready.set()
            return
        audio = pyaudio.PyAudio()
        print(f'[wake] Listening for "{self.word.capitalize()}" (offline).' if mic_switch.is_on() else
              "[wake] Microphone is switched OFF (Ctrl+Alt+Shift+M or the tray icon turns it on).")
        self.ready.set()
        while not self._stop.is_set():
            if self.paused:
                time.sleep(0.1)
                continue
            try:
                self._listen_until_wake(model, audio)
            except OSError as e:  # microphone unplugged / in use: try again shortly
                print(f"[wake] Microphone problem ({e}); retrying in 3 s.")
                time.sleep(3)
        audio.terminate()

    def _record_rest(self, stream, chunks: list, speaking: bool) -> bytes | None:
        """Keep recording after the wake word until ~0.75 s of quiet, so a command said in the same
        breath ("Jarvis, play Believer") is captured whole. Returns all the audio, wake word included."""
        quiet_needed, max_chunks = 3, int(MAX_UTTERANCE_SECONDS * RATE / CHUNK)
        threshold = max(45.0, self.ambient_rms * 2.5)  # same rule as voice.listen
        quiet = 0
        while quiet < quiet_needed and len(chunks) < max_chunks:
            try:
                data = stream.read(CHUNK, exception_on_overflow=False)
            except OSError:
                break
            if audioop.rms(data, 2) >= threshold:
                speaking, quiet = True, 0
            else:
                quiet += 1
            chunks.append(data)
        return b"".join(chunks)

    def _listen_until_wake(self, model, audio: pyaudio.PyAudio) -> None:
        rec = vosk.KaldiRecognizer(model, RATE, json.dumps([self.word, "[unk]"]))
        rec.SetWords(True)
        stream = audio.open(format=pyaudio.paInt16, channels=1, rate=RATE, input=True, frames_per_buffer=CHUNK,
                            input_device_index=mic.device_index())
        self.released.clear()
        utterance: collections.deque = collections.deque(maxlen=int(MAX_UTTERANCE_SECONDS * RATE / CHUNK))
        try:
            while not self._stop.is_set() and not self.paused:
                data = stream.read(CHUNK, exception_on_overflow=False)
                if not mic_switch.is_on():
                    break  # switched off mid-sentence: drop what we heard and close the mic
                utterance.append(data)
                level = audioop.rms(data, 2)
                self._watch_silence(level)
                # Track background noise. Loud chunks (speech) count only up to 2x, so the estimate can
                # climb in a noisy room but a sentence barely moves it.
                self.ambient_rms = 0.95 * self.ambient_rms + 0.05 * min(level, self.ambient_rms * 2 + 1)
                if not rec.AcceptWaveform(data):
                    continue
                words = json.loads(rec.Result()).get("result", [])
                hit = next((i for i, w in enumerate(words)
                            if w.get("word") == self.word and w.get("conf", 0) >= _min_confidence()), None)
                if hit is None:
                    utterance.clear()
                    continue
                more_speech = any(w.get("word") == "[unk]" for w in words[hit + 1:])
                spoken = self._record_rest(stream, list(utterance), more_speech)
                print(f"[wake] Heard \"{self.word}\"? (confidence {words[hit]['conf']:.2f}) checking...")
                utterance.clear()
                self.pause()  # the handler resumes us when Jarvis is done
                try:
                    self.last_confidence = float(words[hit].get("conf", 0))
                    self.last_starts = hit == 0  # the name opened the phrase, after a pause
                    self.on_wake(spoken, self.ambient_rms)
                except Exception as e:
                    print(f"[wake] {e!r}")
                    self.resume()
                return
        finally:
            stream.stop_stream()
            stream.close()
            self.released.set()

    def _watch_silence(self, level: float) -> None:
        """Warn once when the microphone goes dead-silent (muted), and again when sound comes back."""
        if level >= mic.SILENT_PEAK / 5:
            self._silent_chunks = 0
            if self.mic_silent:
                self.mic_silent = False
                print("[mic] Microphone sound is back.")
            return
        self._silent_chunks += 1
        if self._silent_chunks == SILENT_WARN_CHUNKS and not self.mic_silent:
            self.mic_silent = True
            print(f"[mic] {mic.MUTED_HINT}")
