"""Tray icon (bottom-right, by the clock): shows whether Jarvis may use the microphone and flips it.

Left-click toggles the microphone; right-click shows: Microphone on / Open Jarvis / Quit Jarvis.
Cyan icon = listening for "Jarvis"; red crossed-out icon = microphone off.
"""
import threading
from typing import Callable

import pystray
from PIL import Image, ImageDraw

import mic_switch

TOGGLE_HINT = "Ctrl+Alt+Shift+M"


def _picture(on: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    colour = (0, 229, 255, 255) if on else (255, 61, 87, 255)
    d.ellipse((2, 2, 62, 62), fill=(5, 7, 13, 255), outline=colour, width=4)
    d.rounded_rectangle((24, 12, 40, 38), radius=8, fill=colour)    # mic capsule
    d.arc((16, 20, 48, 46), start=0, end=180, fill=colour, width=4)  # cradle
    d.line((32, 46, 32, 52), fill=colour, width=4)
    d.line((24, 52, 40, 52), fill=colour, width=4)
    if not on:
        d.line((12, 12, 52, 52), fill=colour, width=6)               # crossed out
    return img


def _title(name: str, on: bool) -> str:
    return (f'{name}: microphone ON - say "{name}" ({TOGGLE_HINT} to turn off)' if on
            else f"{name}: microphone OFF - not listening ({TOGGLE_HINT} to turn on)")


def start(name: str, open_window: Callable[[], None], quit_app: Callable[[], None]) -> pystray.Icon | None:
    try:
        icon = pystray.Icon(
            "jarvis", _picture(mic_switch.is_on()), _title(name, mic_switch.is_on()),
            menu=pystray.Menu(
                pystray.MenuItem("Microphone on", lambda: mic_switch.toggle(),
                                 checked=lambda item: mic_switch.is_on(), default=True),
                pystray.MenuItem(f"Open {name}", lambda: open_window()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(f"Quit {name}", lambda: quit_app()),
            ),
        )
    except Exception as e:
        print(f"[tray] No tray icon ({e!r}); use {TOGGLE_HINT} to switch the microphone.")
        return None

    def changed(on: bool) -> None:
        icon.icon = _picture(on)
        icon.title = _title(name, on)
        icon.update_menu()

    mic_switch.watch(changed)
    threading.Thread(target=icon.run, name="tray", daemon=True).start()
    return icon
