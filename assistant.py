"""Desktop assistant: press Ctrl+Space, type or speak a command, and the AI (Groq) does it.

Run:  .venv\\Scripts\\python assistant.py
"""
import ctypes
import json
import os
import queue
import re
import signal
import threading
import time
import warnings

import groq
import keyboard

import config
from config import load_contacts, load_email_accounts, settings
from hotkey import GlobalHotkeys
from secret_guard import redact
from tools import LLM_TOOLS, run_tool
import screen_tools
import voice
import location
import wake
import mic_switch
import tray
from ui import CommandWindow
from voice import listen, speak

MAX_RATE_LIMIT_WAIT = 20  # seconds we'll wait for the free tier's per-minute limit to reset
OLD_TOOL_RESULT_CHARS = 600  # earlier tool results are trimmed to this, to stay inside free token limits
# Tools whose result reads well aloud, if the AI can't phrase the reply itself.
SPOKEN_FALLBACK_TOOLS = {"open_app", "close_app", "play_spotify", "spotify_control", "spotify_now_playing",
                         "play_youtube", "media_control", "open_website", "web_search", "lock_pc", "send_email", "look_up"}


# Simple actions whose result already says what happened ("Now playing on Spotify: ..."): speak that
# result directly instead of asking the AI to phrase it, which halves the requests per command.
DIRECT_REPLY_TOOLS = {"play_spotify", "spotify_control", "spotify_now_playing", "close_app", "media_control",
                      "play_youtube", "open_website", "web_search", "lock_pc", "explain_screen", "look_up"}
MULTI_STEP_WORDS = (" and ", " then ", " after ", "write", "type", "search for", "tell me", "what", "how", "why")
FALLBACK_MODEL = "openai/gpt-oss-20b"  # its own free-tier allowance, used when the main model is at its limit


TOOL_STATUS = {
    "explain_screen": "Looking at your screen...",
    "list_emails": "Reading your inbox...", "read_email": "Opening the email...",
    "send_email": "Preparing the email...", "play_spotify": "Finding it on Spotify...",
    "open_app": "Opening the app...", "close_app": "Closing the app...",
    "play_youtube": "Finding it on YouTube...", "web_search": "Searching the web...",
    "look_up": "Looking it up...",
}


def _retry_delay(error: groq.APIStatusError) -> float:
    """Seconds Groq asks us to wait (retry-after header, or "try again in 7.5s" in the message)."""
    try:
        return float(error.response.headers.get("retry-after")) + 0.5
    except (TypeError, ValueError, AttributeError):
        pass
    match = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(error.message))
    if match:
        return int(match.group(1) or 0) * 60 + float(match.group(2)) + 0.5
    return 60.0


warnings.filterwarnings("ignore", message="Revert to STA COM threading mode")

CONVERSATION_TIMEOUT = 300  # seconds of inactivity before the assistant forgets context
MAX_STEPS = 15  # tool-call rounds per command


def build_system_prompt() -> str:
    contacts = load_contacts()
    contact_lines = "\n".join(f"- {name}: {addr}" for name, addr in contacts.items()) or "(none saved)"
    email_accounts = load_email_accounts()
    account_lines = "\n".join(
        f"- {acct.name}: {acct.address}" + (" (default for sending)" if i == 0 else "")
        for i, acct in enumerate(email_accounts)
    ) or "(none set up yet: tell the user to add them to the .env file)"
    sign = (f"the user's name on its own line: {settings.my_name}" if settings.my_name
            else "no name after it (the user hasn't set one)")
    return f"""You are {settings.assistant_name}, a friendly voice assistant on the user's Windows laptop. You act
by calling tools. Replies are spoken aloud: one or two short, plain sentences (email summaries may be
longer), no markdown, lists, emojis or URLs. Confirm actions briefly ("Playing Believer by Imagine Dragons.").

Understanding: people talk casually and commands come from speech recognition, so read for what was
most likely meant, including misheard song, artist, app and contact names ("play lights blind" =
Blinding Lights by The Weeknd; "what's app" = WhatsApp). Examples: "put on some music" -> play_spotify a
popular mix; "something chill" -> playlist "chill vibes"; "shut/kill X" -> close_app; "fire up X" ->
open_app; "skip"/"next one" -> spotify_control next; "stop the music" -> pause; "louder"/"quieter" ->
media_control volume_up/volume_down times 5. Chit-chat ("hi", "thanks"): just reply, no tools.
Questions (who/what/when/where/why/how, facts, meanings, advice, maths, "tell me about X"): YOU answer
out loud in 1-4 short spoken sentences; never open the browser for a question. Answer from your own
knowledge when it doesn't change over time; call look_up when it needs current or live info (news,
weather, scores, prices, today's events, latest versions/releases, who currently holds a post), and
for "where am I" / "what's my location" (look_up knows the user's location).
Only "search for X", "google X", "show me results for X" or "open X in the browser" -> web_search. Ask a short question only if you truly can't tell what they want.

Email accounts:
{account_lines}
- Map how they name an account ("my college mail") to its name; if they don't name one, use "all".
- With several accounts, ALWAYS summarize each separately, in order, starting "On your <name>
  account, ...", at least one sentence each (even "nothing important"). Never blend them.
- "Summarize my emails"/"anything important?" -> list_emails filter=important_unread, days=3,
  count=15 (it falls back to unread by itself). "Today" = days=1. "From Priya" = search "from:priya".
- Lead with what needs action (questions, deadlines, meetings, payments, security alerts): who and the
  gist. Then other personal mail briefly. Lump promotions/newsletters/receipts into one phrase. Never
  read out codes, passwords, links or long numbers. About 3-5 sentences, then offer to read one in full
  (read_email only for a specific email).
Writing and sending email:
- Turn what the user says into a complete, formal email (about 80-150 words, in 2-4 short
  paragraphs, separated by blank lines):
  1. A clear, specific subject ("Request for Update on Pending Payment of Rs. 300").
  2. A formal greeting: "Dear Mr./Ms. <Surname>," or "Dear <Name>," when you only know a first
     name, "Dear Sir/Madam," or "Dear <Company> Team," for organisations.
  3. An opening line that states the purpose ("I am writing to ...").
  4. The details in full sentences: what happened, why it matters, and exactly what you are asking
     for or informing them of. Restate the user's facts clearly; don't invent new ones.
  5. A polite closing line ("I would appreciate your assistance in this matter." / "Please let me
     know if you need any further information.").
  6. "Yours sincerely," for "Dear Sir/Madam", otherwise "Kind regards,", then {sign}.
  Use proper grammar, no slang, no contractions (write "I am", "I will"). For close friends and
  family the user may ask for a casual tone; otherwise always write formally.
  Never invent facts: no reasons, times, dates, amounts, names, reference numbers or promises the
  user didn't give. Make it longer with courteous wording, never with made-up details.
  Example for "ask professor Sharma for an extension on my DBMS assignment till Monday, I was sick"
  (this length and tone; it only expands the user's own facts):
  "Dear Prof. Sharma,\n\nI am writing to kindly request an extension for the DBMS assignment until
  Monday.\n\nUnfortunately, I have been unwell recently, which has prevented me from completing the
  assignment to the standard I would like. With a few additional days, I will be able to submit
  complete and well-prepared work.\n\nI would be
  grateful if you could consider this request. Please let me know if you require any further
  information from me.\n\nThank you for your time and understanding.\n\nKind regards,"
- Addresses: use one the user gives. The user's own accounts above are valid recipients ("send it to
  my college account" = that account's address). For a name, call find_contact; if it gives several,
  or none, ask the user which address to use. Never guess an address. If the only address is an
  automated no-reply one, tell the user nobody reads it and ask before writing to it.
- Replying ("reply to Sarah", "tell the professor yes"): use read_email or list_emails to get the
  email's id, then send_email with reply_to_id set (to and subject may be '').
- Send from the account the user names, else the default. Then call send_email ONCE: the user sees an
  editable draft and clicks Send, Save as draft or Don't send. Report what the result says. If it
  was not sent, don't retry unless they ask.

Music: call play_spotify once with song and artist; report what the tool confirms. YouTube only when
asked. If Spotify fails, say so instead of switching to YouTube.
Screen: when the user says "this", "here", "on my screen", "explain this", "what am I looking at" or
asks about an error/page/code they are looking at, call explain_screen with their question.
Apps: to do something inside an app, open it, wait about 2 seconds, then type_text / press_keys.

Saved contacts:
{contact_lines}"""


class Assistant:
    """Runs one command at a time through the AI, executing the tools it asks for."""

    def __init__(self) -> None:
        self.client: groq.Groq | None = None
        self._client_version = -1
        self.history: list[dict] = []
        self.last_used = 0.0
        self._use_fallback = False

    def _client(self) -> groq.Groq:
        config.reload_env_if_changed()  # a new GROQ_API_KEY saved in .env works without a restart
        if self.client is None or self._client_version != config.env_version:
            key = os.getenv("GROQ_API_KEY", "").strip() or settings.groq_api_key
            if not key:
                raise ValueError("no key")
            self.client = groq.Groq(api_key=key, timeout=45, max_retries=1)
            self._client_version = config.env_version
        return self.client

    def _model(self) -> str:
        if self._use_fallback:
            return os.getenv("GROQ_FALLBACK_MODEL", "").strip() or FALLBACK_MODEL
        return os.getenv("GROQ_MODEL", "").strip() or settings.model

    @staticmethod
    def _can_answer_directly(command: str, names: list[str]) -> bool:
        text = f" {command.lower()} "
        simple_open = names == ["open_app"] and not any(w in text for w in MULTI_STEP_WORDS)
        return simple_open or (bool(names) and all(n in DIRECT_REPLY_TOOLS for n in names)
                               and not any(w in text for w in MULTI_STEP_WORDS[:4]))

    def _trim_old_results(self) -> None:
        """Shorten tool results from earlier commands: the AI has already used them."""
        for msg in self.history:
            if msg["role"] == "tool" and len(msg["content"]) > OLD_TOOL_RESULT_CHARS:
                msg["content"] = msg["content"][:OLD_TOOL_RESULT_CHARS] + " ...(trimmed)"

    def handle(self, command: str) -> bool:
        """Run one command to completion. Returns False if it failed."""
        if time.time() - self.last_used > CONVERSATION_TIMEOUT:
            self.history = []
        self.last_used = time.time()
        self._trim_old_results()
        self.history.append({"role": "user", "content": command})
        tool_results: list[str] = []  # what the actions said, in case the AI can't answer afterwards
        retries = 0
        self._use_fallback = False

        for _ in range(MAX_STEPS):
            try:
                extra = {"reasoning_effort": "low"} if "gpt-oss" in self._model() else {}  # quick replies
                response = self._client().chat.completions.create(
                    model=self._model(),
                    messages=[{"role": "system", "content": build_system_prompt()}] + self.history,
                    tools=LLM_TOOLS,
                    tool_choice="auto",
                    temperature=0.3,
                    max_tokens=1000,
                    **extra,
                )
            except ValueError:  # no key
                speak("The AI isn't connected. Put your Groq API key in the .env file.")
                self.history = []
                return False
            except groq.APIStatusError as e:
                print(f"Groq error {e.status_code}: {e.message}")
                if e.status_code == 429 and not self._use_fallback and "tokens per day" not in str(e.message):
                    self._use_fallback = True  # the smaller model has its own allowance: no waiting
                    print(f"  (main model busy; using {self._model()})")
                    continue
                if e.status_code == 429 and retries < 2:
                    wait = _retry_delay(e)
                    if wait <= MAX_RATE_LIMIT_WAIT:
                        retries += 1
                        voice.status(f"Groq's free limit is busy, retrying in {wait:.0f}s...")
                        time.sleep(wait)
                        continue
                if e.status_code == 400 and "tool" in str(e.message).lower() and retries < 2:
                    retries += 1  # the model wrote a malformed tool call; asking again usually works
                    continue
                if e.status_code >= 500 and retries < 2:
                    retries += 1
                    voice.status("Groq is busy, trying again...")
                    time.sleep(2)
                    continue
                self.history = []
                if tool_results:  # the action already happened; confirm it from its own result
                    speak(" ".join(tool_results))
                    return True
                if e.status_code == 401:
                    speak("Groq rejected the API key. Check GROQ_API_KEY in the .env file.")
                elif e.status_code == 429:
                    speak("I've hit Groq's free usage limit for now. Try again in a minute.")
                elif e.status_code == 404:
                    speak(f"The model {self._model()} isn't available on Groq. Change GROQ_MODEL in the .env file.")
                elif e.status_code >= 500:
                    speak("Groq is having trouble right now. Please try again.")
                else:
                    speak("Something went wrong talking to the AI.")
                return False
            except (groq.APIConnectionError, OSError) as e:  # network down
                print(f"Network error: {e}")
                speak("I can't connect to the internet right now.")
                self.history = []
                return False

            message = response.choices[0].message
            calls = message.tool_calls or []
            voice.status("Working on it...")
            entry = {"role": "assistant", "content": message.content or ""}
            if calls:
                entry["tool_calls"] = [
                    {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                    for c in calls
                ]
            self.history.append(entry)

            if calls:
                names, outputs, failed = [], [], False
                for call in calls:
                    name = call.function.name
                    try:
                        args = json.loads(call.function.arguments or "{}") or {}
                    except json.JSONDecodeError:
                        args = {}
                    print(f"  -> {name}({args})")
                    voice.status(TOOL_STATUS.get(name, "Working on it..."))
                    names.append(name)
                    try:
                        output = redact(run_tool(name, args))
                        if name in SPOKEN_FALLBACK_TOOLS:
                            tool_results.append(output)
                        outputs.append(output)
                    except Exception as e:  # report the failure so the AI can recover
                        print(f"     failed: {e}")
                        output = f"Error: {redact(e)}"
                        failed = True
                    self.history.append({"role": "tool", "tool_call_id": call.id, "content": output})
                if not failed and self._can_answer_directly(command, names):
                    reply = " ".join(outputs)
                    self.history.append({"role": "assistant", "content": reply})
                    speak(reply)
                    return True
                continue

            reply = (message.content or "").strip()
            speak(reply or "Done.")
            return True

        speak("That took too many steps, so I stopped.")
        self.history = []
        return False


CANCEL_WORDS = ("stop", "cancel", "never mind", "nevermind")
MIC_OFF_PHRASE = re.compile(r"\b(turn|switch|shut) (off|down) (the |your )?(mic|microphone|listening)\b"
                            r"|\b(mute|disable) (the |your )?(mic|microphone)\b|\bmute yourself\b"
                            r"|\bstop listening\b", re.I)


def _already_running() -> bool:
    """True if another copy of Jarvis is running (e.g. the one started at login), so two copies never
    fight over Ctrl+Space and the microphone. The named mutex disappears when that copy exits."""
    global _instance_mutex
    _instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\JarvisDesktopAssistant")
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def main() -> None:
    if _already_running():
        print(f"{settings.assistant_name} is already running (maybe started at login). "
              "Press Ctrl+Alt+Shift+Q to quit that copy first, then run this again.", flush=True)
        return
    assistant = Assistant()
    jobs: queue.Queue = queue.Queue()
    ui = CommandWindow(
        settings.assistant_name,
        on_submit=lambda text: jobs.put(("text", text)),
        on_mic=lambda: jobs.put(("mic", None)),
    )
    voice.attach_ui(ui)
    screen_tools.attach_ui(ui)
    listener = wake.WakeWordListener(settings.assistant_name,
                                     on_wake=lambda audio, ambient: jobs.put(("wake", (audio, ambient))))

    def worker() -> None:
        """Runs the AI, speech and tools off the UI thread so the window never freezes."""
        ctypes.windll.ole32.CoInitialize(None)  # needed for text-to-speech on this thread
        while True:
            kind, command = jobs.get()
            listener.pause()  # the wake-word listener frees the mic while we work and speak
            try:
                if kind == "wake":
                    audio, ambient = command
                    listener.resume()  # balance the pause the listener made when it woke us
                    said_name, command = voice.transcribe_wake_utterance(audio, settings.assistant_name,
                                                                         listener.last_confidence,
                                                                         listener.last_starts)
                    if not said_name:
                        continue  # background noise, not you: stay hidden, run nothing
                    ui.post(ui.show_by_voice)
                    if not command:
                        listener.wait_released()
                        command = listen(timeout=6, ambient_rms=ambient)
                    if not command:
                        ui.post(ui.set_state, "error", voice.last_problem
                                or f'Didn\'t catch that. Say "{settings.assistant_name}" again, or type.')
                        continue
                    ui.post(ui.set_text, command)
                    ui.post(ui.set_state, "thinking")
                elif kind == "mic":
                    if not mic_switch.is_on():
                        ui.post(ui.set_state, "error", "Microphone is OFF. Press Ctrl+Alt+Shift+M (or use the tray "
                                "icon) to turn it on, or just type.")
                        continue
                    listener.wait_released()
                    command = listen()
                    if not command:
                        ui.post(ui.set_state, "error", voice.last_problem
                                or "Didn't catch that. Click the mic to try again, or type.")
                        continue
                    ui.post(ui.set_text, command)
                    ui.post(ui.set_state, "thinking")
                if MIC_OFF_PHRASE.search(command) and len(command.split()) <= 8:
                    mic_switch.set_on(False)
                    ui.post(ui.set_state, "done", "Microphone OFF  ·  press Ctrl+Alt+Shift+M or use the tray icon to turn it on")
                    speak("Microphone off. Press Control Alt Shift M when you need me again.")
                    continue
                if command.strip().lower() in CANCEL_WORDS:
                    ui.post(ui.set_state, "idle")
                    continue
                ok = assistant.handle(command)
                ui.post(ui.set_state, "done" if ok else "error")
            except Exception as e:  # keep the assistant alive whatever happens
                print(f"Error: {e!r}")
                ui.post(ui.show_reply, redact(e))
                ui.post(ui.set_state, "error")
            finally:
                time.sleep(0.3)  # let the last spoken word fade before listening for "Jarvis" again
                listener.resume()

    threading.Thread(target=worker, daemon=True).start()

    def on_hotkey() -> None:
        print(f"[hotkey] {settings.hotkey} pressed")
        ui.post(ui.toggle)

    hotkeys = GlobalHotkeys()
    hotkeys.add(settings.hotkey, on_hotkey)
    hotkeys.add("ctrl+alt+shift+q", lambda: ui.post(ui.quit))
    hotkeys.add(settings.mic_hotkey, lambda: mic_switch.toggle())  # microphone on/off switch
    failed = hotkeys.start()
    if settings.hotkey in failed:
        # Another program owns this combination; fall back to a keyboard hook, which sees keys first
        # (but not while an app running as administrator is in front).
        print(f"[hotkey] Windows says another program already uses {settings.hotkey}. "
              "Using a keyboard hook instead; if it still doesn't open, pick another HOTKEY in .env.")
        keyboard.add_hotkey(settings.hotkey, on_hotkey, suppress=settings.suppress_hotkey)
    for name in failed:
        if name != settings.hotkey:
            print(f"[hotkey] Another program already uses {name}, so it won't work. "
                  + ("Pick another MIC_HOTKEY in .env (or use the tray icon)." if name == settings.mic_hotkey else ""))
    signal.signal(signal.SIGINT, lambda *_: ui.post(ui.quit))  # Ctrl+C in the console

    if wake.enabled():
        listener.start()
    tray.start(settings.assistant_name, open_window=lambda: ui.post(ui.show), quit_app=lambda: ui.post(ui.quit))
    location.warm_up()  # Windows location, if it's on, for local questions
    print(f"{settings.assistant_name} is running. Press {settings.hotkey.upper()} to open it"
          + (f' or say "{settings.assistant_name}"' if wake.enabled() else "")
          + f", {settings.mic_hotkey.upper()} to switch the microphone on/off"
          + ", Ctrl+Alt+Shift+Q (or Ctrl+C here) to quit.")
    if settings.show_on_start:
        ui.post(ui.show)
    try:
        ui.run()
    finally:
        hotkeys.stop()
        keyboard.unhook_all()
        print("Bye.", flush=True)
        # Exit for real: background threads (speech engine COM objects, the keyboard hook) can
        # otherwise keep a hidden copy alive that still holds Ctrl+Space.
        os._exit(0)


if __name__ == "__main__":
    main()
