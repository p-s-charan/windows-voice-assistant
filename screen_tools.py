"""Feature: "explain what's on my screen".

Takes a screenshot (with Jarvis's own window hidden for a moment) and asks a Groq model that can read
images (qwen/qwen3.8-27b by default) to explain it. The screenshot only goes to Groq, only when the
user asks, and is never saved to disk.
"""
import base64
import io
import os
import re
import threading
import time

import groq
from PIL import ImageGrab

import config
from secret_guard import redact

VISION_MODEL_DEFAULT = "qwen/qwen3.8-27b"
MAX_WIDTH = 1600  # big enough to read normal text, small enough to send quickly

_ui = None  # the CommandWindow, set by attach_ui
_client = None
_client_version = -1


def attach_ui(ui) -> None:
    global _ui
    _ui = ui


def _groq() -> groq.Groq:
    global _client, _client_version
    config.reload_env_if_changed()
    if _client is None or _client_version != config.env_version:
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            raise ValueError("No Groq key in .env (GROQ_API_KEY), so I can't look at the screen.")
        _client = groq.Groq(api_key=key, timeout=60, max_retries=1)
        _client_version = config.env_version
    return _client


def _on_ui_thread(fn) -> None:
    """Run fn on the Tk thread and wait for it (or run it directly when there's no window)."""
    if _ui is None:
        return
    if threading.current_thread() is threading.main_thread():
        fn()
        return
    done = threading.Event()

    def run():
        try:
            fn()
        finally:
            done.set()
    _ui.post(run)
    done.wait(3)


def _set_jarvis_visible(visible: bool) -> None:
    def apply():
        try:
            _ui.root.attributes("-alpha", 1.0 if visible else 0.0)
            _ui.root.update_idletasks()
        except Exception:
            pass
    _on_ui_thread(apply)


def capture_screen():
    """Screenshot of the main screen, without Jarvis's window in it."""
    _set_jarvis_visible(False)
    try:
        time.sleep(0.35)  # let Windows repaint what was behind the window
        image = ImageGrab.grab()
    finally:
        _set_jarvis_visible(True)
    if image.width > MAX_WIDTH:
        image = image.resize((MAX_WIDTH, round(image.height * MAX_WIDTH / image.width)))
    return image.convert("RGB")


def _as_data_url(image) -> str:
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


PROMPT = """The user is looking at the screenshot above and asked: "{question}"

Answer as their voice assistant, out loud:
- First say in one sentence what is on the screen (which app or website, and what it shows).
- Then explain what they asked about: what it means, how it works, or what to do. If it is code, an
  error, a chart, a form or a document, explain the important part in plain words.
- Plain spoken sentences, no markdown, no lists, no symbols. About 60-150 words unless they asked for
  more detail.
- If the screen shows passwords, keys, card numbers or codes, don't read them out.
- If you can't read something clearly, say so instead of guessing."""


def explain_screen(question: str = "") -> str:
    question = (question or "").strip() or "Explain what's on my screen."
    image = capture_screen()
    model = os.getenv("GROQ_VISION_MODEL", "").strip() or VISION_MODEL_DEFAULT
    reply = _groq().chat.completions.create(
        model=model,
        temperature=0.3,
        max_tokens=1500,
        messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": _as_data_url(image)}},
            {"type": "text", "text": PROMPT.format(question=question)},
        ]}],
    )
    text = reply.choices[0].message.content or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)  # some models show their reasoning
    text = re.sub(r"\*\*|__|`", "", text)                    # bold / code marks, not a lone * (multiply)
    text = re.sub(r"(?m)^\s*(#{1,6}|[-*]|\d+\.)\s+", "", text).strip()  # headings and list bullets
    return redact(text) or "I looked at the screen but couldn't work out what it shows."
