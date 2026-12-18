r"""Microphone check: records one sentence, shows how loud it is and what Groq Whisper hears.

Run:  .venv\Scripts\python mic_test.py          (default microphone)
      .venv\Scripts\python mic_test.py 9        (a specific device number from the list)
"""
import array
import math
import sys
import wave
import winsound
from pathlib import Path

import pyaudio
import speech_recognition as sr

import voice

SENTENCE = "play highest in the room by travis scott"
OUT = Path(__file__).resolve().parent / "mic_test.wav"


def level(data: bytes) -> tuple[int, int]:
    samples = array.array("h", data)
    rms = int(math.sqrt(sum(s * s for s in samples) / max(1, len(samples))))
    return rms, max((abs(s) for s in samples), default=0)


pa = pyaudio.PyAudio()
print("Microphones:")
for i in range(pa.get_device_count()):
    d = pa.get_device_info_by_index(i)
    if d["maxInputChannels"] > 0 and pa.get_host_api_info_by_index(d["hostApi"])["name"] == "MME":
        print(f"  {i}: {d['name']}")
device = int(sys.argv[1]) if len(sys.argv) > 1 else None
name = pa.get_device_info_by_index(device)["name"] if device is not None else pa.get_default_input_device_info()["name"]
print(f"\nUsing: {name}")

input(f'\nPress Enter, wait for the beep, then say:  "{SENTENCE}"')
recognizer = sr.Recognizer()
recognizer.pause_threshold = 1.2
with sr.Microphone(device_index=device, sample_rate=16000) as source:
    recognizer.adjust_for_ambient_noise(source, duration=0.6)
    winsound.Beep(880, 120)
    print("Listening...")
    try:
        audio = recognizer.listen(source, timeout=8, phrase_time_limit=10)
    except sr.WaitTimeoutError:
        raise SystemExit("Heard nothing at all. The mic may be muted, blocked, or the wrong device.")

raw = audio.get_raw_data(convert_rate=16000, convert_width=2)
with wave.open(str(OUT), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(raw)

rms, peak = level(raw)
seconds = len(raw) / 32000
print(f"\nRecorded {seconds:.1f}s   loudness (RMS) {rms}   peak {peak} of 32767")
if peak < 3000:
    print("-> VERY QUIET. Raise the mic volume: Settings > System > Sound > your microphone > Input volume.")
elif peak > 32000:
    print("-> TOO LOUD / distorted. Lower the input volume a bit.")
else:
    print("-> Volume looks fine.")
print("Groq Whisper heard:", voice._transcribe_with_groq(audio))
try:
    print("Google heard:", voice._transcribe_with_google(audio))
except Exception as e:
    print("Google heard: (error)", e)
print(f"Saved the recording to {OUT} - play it to hear what the assistant hears.")
