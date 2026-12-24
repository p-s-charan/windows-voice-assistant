"""The microphone switch: one place that says whether Jarvis may use the microphone at all.

Off means: the wake-word listener closes the microphone (the Windows mic indicator goes away), saying
"Jarvis" does nothing, and the popup's mic button won't record. Typing still works.

Flip it with Ctrl+Alt+Shift+M, the tray icon (right-click > Microphone on), or a right-click on the popup's
mic button. The choice is remembered across restarts in jarvis_state.json (kept off GitHub).
"""
import json
import threading
from pathlib import Path
from typing import Callable

STATE_FILE = Path(__file__).resolve().parent / "jarvis_state.json"

_lock = threading.Lock()
_watchers: list[Callable[[bool], None]] = []


def _load() -> bool:
    try:
        return bool(json.loads(STATE_FILE.read_text(encoding="utf-8")).get("microphone_on", True))
    except (OSError, ValueError, AttributeError):
        return True  # no saved choice yet: on, as before


_on = _load()


def is_on() -> bool:
    return _on


def set_on(on: bool) -> None:
    global _on
    with _lock:
        if on == _on:
            return
        _on = on
        try:
            STATE_FILE.write_text(json.dumps({"microphone_on": on}), encoding="utf-8")
        except OSError as e:
            print(f"[mic] Couldn't save the microphone switch ({e}); it resets on restart.")
    print("[mic] Microphone switched ON: Jarvis can hear you again." if on else
          "[mic] Microphone switched OFF: Jarvis has released the mic and won't react to its name.")
    for watcher in list(_watchers):
        try:
            watcher(on)
        except Exception as e:
            print(f"[mic] {e!r}")


def toggle() -> bool:
    set_on(not _on)
    return _on


def watch(callback: Callable[[bool], None]) -> None:
    """callback(on) runs (on the thread that flipped the switch) whenever it changes."""
    _watchers.append(callback)
