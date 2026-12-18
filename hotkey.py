"""Global hotkey using the Windows RegisterHotKey API.

Unlike a keyboard hook, this works even when the app in front is running as administrator, and
Windows tells us if another program already owns the combination.
"""
import ctypes
import threading
from ctypes import wintypes
from typing import Callable

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_NOREPEAT = 0x4000
MODIFIERS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8, "windows": 0x8}
KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}


def parse(hotkey: str) -> tuple[int, int]:
    mods, vk = 0, None
    for part in hotkey.lower().replace(" ", "").split("+"):
        if part in MODIFIERS:
            mods |= MODIFIERS[part]
        elif part in KEYS:
            vk = KEYS[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        else:
            raise ValueError(f"Unknown key '{part}' in hotkey '{hotkey}'")
    if vk is None:
        raise ValueError(f"Hotkey '{hotkey}' has no main key")
    return mods, vk


class GlobalHotkeys:
    def __init__(self) -> None:
        self._bindings: list[tuple[int, int, Callable[[], None], str]] = []
        self._thread_id = None
        self.failed: list[str] = []

    def add(self, hotkey: str, callback: Callable[[], None]) -> None:
        mods, vk = parse(hotkey)
        self._bindings.append((mods, vk, callback, hotkey))

    def start(self) -> list[str]:
        """Register everything on a background thread. Returns the hotkeys that could not be registered."""
        ready = threading.Event()

        def loop() -> None:
            self._thread_id = kernel32.GetCurrentThreadId()
            callbacks = {}
            for i, (mods, vk, callback, name) in enumerate(self._bindings, start=1):
                if user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                    callbacks[i] = callback
                else:
                    self.failed.append(name)
            ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in callbacks:
                    callbacks[msg.wParam]()
            for i in callbacks:
                user32.UnregisterHotKey(None, i)

        threading.Thread(target=loop, daemon=True, name="hotkeys").start()
        ready.wait(3)
        return self.failed

    def stop(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
