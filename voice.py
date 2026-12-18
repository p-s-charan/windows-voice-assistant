"""Speech in/out. Runs on the assistant's worker thread and reports to the command window.

Voice commands are transcribed by Groq's Whisper, which copes far better with accents, mumbling and names
of songs, artists and apps than the free Google recognizer. The free recognizer is kept as a
fallback (for example when the Groq free-tier limit is hit).
"""
import threading
import winsound

import pyttsx3
import speech_recognition as sr

import mic
from config import load_contacts, settings
from secret_guard import redact

_engine = None
_ui = None  # the CommandWindow, once attached
_groq = None

_recognizer = sr.Recognizer()
_recognizer.pause_threshold = 1.2        # seconds of silence that end a command (people pause mid-sentence)
_recognizer.non_speaking_duration = 0.5
# A fixed threshold, set from the room's noise each time. (The "dynamic" mode slid the threshold down to
# nothing in a quiet room, so a recording never ended and Whisper got 20 s of hiss.)
_recognizer.dynamic_energy_threshold = False
MIN_THRESHOLD = 45.0   # never start recording on less than this (laptop-mic hiss is 0-15)

# Why the last listen() heard nothing, in words for the window (empty when it worked).
last_problem = ""
_peak = 0.0

def attach_ui(ui) -> None:
    global _ui
    _ui = ui


def status(message: str) -> None:
    """Show a progress message in the window."""
    if _ui is not None:
        _ui.post(_ui.set_state, "thinking", message)


def speak(text: str) -> None:
    global _engine
    text = redact(text)
    print(f"{settings.assistant_name}: {text}")
    if _ui is not None:
        _ui.post(_ui.show_reply, text)
    if not settings.speak_replies or not text:
        return
    if _ui is not None:
        _ui.post(_ui.set_speaking, True)
    try:
        import natural_voice
        if natural_voice.available():  # human-like ElevenLabs voice, when a key is in .env
            try:
                natural_voice.speak(text)
                return
            except Exception as e:  # out of free credits, offline...: the Windows voice takes over
                print(f"[voice] {redact(e)}")
        try:
            _say_with_windows_voice(text)
        except Exception as e:  # no SAPI voice? fall back to pyttsx3
            print(f"[voice] Windows voice failed ({e!r}); using pyttsx3.")
            if _engine is None:  # created lazily, on the thread that uses it
                _engine = pyttsx3.init()
                _engine.setProperty("rate", 185)
            _engine.say(text)
            _engine.runAndWait()
    finally:
        if _ui is not None:
            _ui.post(_ui.set_speaking, False)


_voices = threading.local()  # one Windows voice per thread (COM objects belong to the thread that made them)


def _say_with_windows_voice(text: str) -> None:
    """Speak through Windows' own SAPI voice and wait until it finishes.

    pyttsx3 has a bug on Windows: after the first runAndWait() it returns at once without a sound, so only
    Jarvis's first reply was ever heard. Talking to SAPI directly speaks every reply."""
    voice = getattr(_voices, "sapi", None)
    if voice is None:
        import comtypes.client
        try:
            comtypes.CoInitialize()
        except OSError:
            pass  # this thread already set up COM
        voice = comtypes.client.CreateObject("SAPI.SpVoice")
        voice.Rate = 0  # Windows' normal pace (about pyttsx3's 185 words a minute)
        _voices.sapi = voice
    voice.Speak(text, 0)  # 0 = speak now and wait until done


def _groq_key() -> str:
    import os
    import config
    config.reload_env_if_changed()  # a new key saved in .env works straight away
    return os.getenv("GROQ_API_KEY", "").strip() or settings.groq_api_key


def _transcribe_with_groq(audio: sr.AudioData, hint: str | None = None) -> str | None:
    """Groq's free Whisper. The prompt tells it the vocabulary (apps, songs, contacts) to expect."""
    global _groq
    import config
    import groq

    if _groq is None or _groq[0] != config.env_version:
        _groq = (config.env_version, groq.Groq(api_key=_groq_key(), timeout=20, max_retries=1))
    contacts = ", ".join(load_contacts()) or "none"
    hint = hint or ("Voice command to a Windows assistant: open or close apps (Spotify, WhatsApp, Chrome, VS Code), "
            f"play songs by artist, read or send email. Contacts: {contacts}.")
    result = _groq[1].audio.transcriptions.create(
        file=("command.wav", audio.get_wav_data(convert_rate=16000)),
        model=settings.transcribe_model,
        prompt=hint[:800],
        language=settings.speech_language.split("-")[0],
        temperature=0,
        response_format="json",
    )
    text = (getattr(result, "text", "") or "").strip().strip('"').strip()
    # Whisper sometimes "hears" these in silence or echoes the prompt; treat them as nothing heard.
    if (not text or text.lower().rstrip(".!") in ("thank you", "thanks for watching", "you", "contacts", "contacts: none")
            or text.startswith(("Voice command to", "Contacts:")) or text.startswith(hint[:20])):
        return None
    return text


def _transcribe_with_google(audio: sr.AudioData) -> str | None:
    try:
        return _recognizer.recognize_google(audio, language=settings.speech_language)
    except sr.UnknownValueError:
        return None


def transcribe(audio: sr.AudioData, hint: str | None = None) -> str | None:
    audio = sr.AudioData(mic.louder(audio.frame_data, audio.sample_width), audio.sample_rate, audio.sample_width)
    if _groq_key():
        try:
            return _transcribe_with_groq(audio, hint)
        except Exception as e:  # limit hit, network blip... fall back below
            print(f"Groq transcription failed ({e}); using Google speech recognition.")
    try:
        return _transcribe_with_google(audio)
    except sr.RequestError as e:  # no internet
        print(f"Speech service error: {e}")
        return None


def _tap_levels(source) -> None:
    """Report the loudness of every chunk the recogniser reads to the window (just a number)."""
    import audioop
    stream = source.stream
    original = stream.read

    def read(size):
        global _peak
        data = original(size)
        try:
            level = audioop.rms(data, source.SAMPLE_WIDTH)
            _peak = max(_peak, level)
            if _ui is not None:
                _ui.feed_level(level)
        except Exception:
            pass
        return data
    stream.read = read


def _measure_noise(source, seconds: float = 0.5) -> float:
    """Typical background loudness. (speech_recognition's own calibration starts from 300 and can't get
    down to a quiet laptop mic's level in under a second, so quiet voices never started a recording.)"""
    import audioop
    levels = []
    for _ in range(max(1, int(seconds * source.SAMPLE_RATE / source.CHUNK))):
        levels.append(audioop.rms(source.stream.read(source.CHUNK), source.SAMPLE_WIDTH))
    levels.sort()
    return float(levels[len(levels) // 2])  # the median ignores a single click or bump


def _nothing_heard(reason: str) -> None:
    global last_problem
    last_problem = reason
    print(f"[mic] {reason}")


def listen(timeout: float = 8, phrase_limit: float = 20, ambient_rms: float | None = None) -> str | None:
    """Record one spoken command and transcribe it. Returns None if nothing was understood;
    last_problem then says why (muted mic, no speech, not understood).

    ambient_rms: background-noise level already measured (by the wake-word listener), so we can start
    recording at once instead of spending 0.6 s calibrating while the user is already talking."""
    global _peak, last_problem
    last_problem, _peak = "", 0.0
    try:
        with sr.Microphone(device_index=mic.device_index(), sample_rate=16000) as source:
            _tap_levels(source)  # measures loudness (and moves the window's animation with your voice)
            if ambient_rms is None:
                status("Adjusting to background noise...")
                ambient_rms = _measure_noise(source)
            _recognizer.energy_threshold = max(MIN_THRESHOLD, ambient_rms * 2.5)
            if _ui is not None:
                _ui.post(_ui.set_state, "listening")
            winsound.Beep(880, 120)  # "I'm listening" cue
            print(f"Listening... (starts at loudness {_recognizer.energy_threshold:.0f})")
            audio = _recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_limit)
    except sr.WaitTimeoutError:
        if _peak < mic.SILENT_PEAK:
            _nothing_heard(mic.MUTED_HINT)
        else:
            _nothing_heard(f"Didn't hear you start speaking (loudest sound {_peak:.0f}). Speak a little louder or closer.")
        return None
    except OSError as e:  # no microphone, or it is in use
        _nothing_heard(f"Couldn't open the microphone ({e}). Is another app using it?")
        return None
    winsound.Beep(660, 80)
    if _peak < mic.SILENT_PEAK:  # recorded, but only silence: don't let Whisper invent words
        _nothing_heard(mic.MUTED_HINT)
        return None
    status("Transcribing...")
    text = transcribe(audio)
    if text:
        print(f"You: {text}")
    else:
        _nothing_heard("Heard you, but couldn't make out the words. Please try again.")
    return text


# What Whisper writes for "Jarvis" (it sometimes mishears the name slightly).
WAKE_SPELLINGS = ("jarvis", "jarvis's", "jervis", "jarvice", "javis", "jarvas", "jarves", "jarwis",
                  "jarviz", "jarvees", "charvis", "jarvi")


WAKE_HINT = "Jarvis, open Spotify. Jarvis, what's the weather? Jarvis."


def _sounds_like_name(word: str, names: set) -> bool:
    """Whisper's spellings of the name, including near misses like "Darius" or "Jarvus"."""
    import difflib
    if word in names or difflib.SequenceMatcher(None, word, "jarvis").ratio() >= 0.6:
        return True
    # Same shape: a "v" and a closing "s" ("Divers", "Divas", "Drivers", "Davis")
    return 4 <= len(word) <= 8 and "v" in word and word.endswith("s")


def transcribe_wake_utterance(raw: bytes, wake_word: str, confidence: float = 0.0,
                              starts: bool = False) -> tuple[bool, str | None]:
    """Double-check a wake-word hit with Whisper. Returns (name_was_said, command_after_it).

    The offline detector sometimes fires on TV, videos or chatter; a real call has the name within
    the first few words, so longer speech without the name is ignored. Two exceptions, for a very
    confident offline hit (>= 0.95):
      - Whisper heard next to nothing (junk like "Contacts." on a quiet mic): open and listen.
      - The name was the first word after a pause and Whisper just left it out
        ("Jarvis, what are my emails" -> "What are my emails?"): run what it heard as the command."""
    import audioop
    import re
    loudest = max((audioop.rms(raw[i:i + 8000], 2) for i in range(0, len(raw), 8000)), default=0)
    # A silent clip has no name in it; Whisper would only echo the hint back ("Jarvis.").
    text = "" if loudest < mic.SILENT_PEAK else (transcribe(sr.AudioData(raw, 16000, 2), hint=WAKE_HINT) or "").strip()
    names = {wake_word.lower(), *WAKE_SPELLINGS}
    words = re.findall(r"[a-z']+", text.lower())
    if len(words) > 2 and len(set(words)) <= 2:  # "Contacts, Contacts, Codes." = Whisper stuck, not speech
        text, words = "", []
    elif len(words) == 2 and len(set(words)) == 1:
        text, words = "", []
    # Two-word ways Whisper hears the name on this mic: "That was, open Spotify" = "Jarvis, open Spotify".
    joined = text if confidence < 0.95 else re.sub(r"^\W*(that was|that's|jar was|jar vis|java's|java is|dar was)\b", "Jarvis", text, count=1, flags=re.I)
    if joined != text:
        text = joined
        words = re.findall(r"[a-z']+", text.lower())
    at = next((i for i, w in enumerate(words[:4]) if _sounds_like_name(w, names)), None)
    if at is None:
        sure = confidence >= 0.95
        if sure and starts and len(words) > 3:  # a real sentence, not a scrap like "Contacts, Ws."
            command = text.strip(" ,.!?")
            print(f"[wake] Name missing from Whisper's text, but you started with it. You: {command}")
            return True, command
        if sure and len(words) <= 3:
            print(f"[wake] Whisper unsure (heard: {text[:40]!r}), but the name was clear: listening.")
            return True, None
        print(f"[wake] False start ignored (heard: {text[:60]!r})")
        return False, None
    # Drop everything up to and including the name ("Hey Darius, open Spotify" -> "open Spotify").
    spoken = re.findall(r"[A-Za-z']+|[^A-Za-z']+", text)
    seen = 0
    for i, piece in enumerate(spoken):
        if re.fullmatch(r"[A-Za-z']+", piece):
            if seen == at:
                command = "".join(spoken[i + 1:]).strip(" ,.!?")
                break
            seen += 1
    else:
        command = ""
    if command:
        print(f"You: {command}")
    return True, command or None


def confirm(title: str, message: str) -> bool:
    if _ui is not None:
        return _ui.confirm(title, message)
    from tkinter import messagebox
    return messagebox.askyesno(title, message)


def confirm_send(sender: str, to: str, cc: str, subject: str, body: str, warning: str = "") -> dict:
    """Show the email for approval. Returns {"action": "send"|"draft"|"cancel", "to", "cc", "subject", "body"}
    with the final, possibly edited, text. "send" only when the user clicks Send email."""
    if _ui is not None:
        return _ui.confirm_send(sender, to, cc, subject, body, warning)
    from tkinter import messagebox  # no window (e.g. a script): plain dialog that defaults to No
    preview = (warning + "\n\n" if warning else "") + f"From: {sender}\nTo: {to}\n" + (f"Cc: {cc}\n" if cc else "") + f"Subject: {subject}\n\n{body}"
    ok = messagebox.askyesno("Send this email?", preview, icon="warning", default="no") is True
    return {"action": "send" if ok else "cancel", "to": to, "cc": cc, "subject": subject, "body": body}
