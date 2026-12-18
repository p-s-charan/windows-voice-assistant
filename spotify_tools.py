"""Spotify playback.

Two ways to play, picked automatically:

* Free account (default): drive the Spotify desktop app itself. Spotify is started with Chromium's
  accessibility switch on, so its buttons ("Play Blinding Lights", "Next", ...) can be found and
  pressed through Windows UI Automation. Spotify's window title shows "Artist - Song" while
  something plays, which is how we confirm it worked.
* Premium + SPOTIFY_CLIENT_ID/SECRET in .env: use the Spotify Web API (more reliable), falling
  back to the app method if the API refuses.
"""
import os
import re
import subprocess
import time
import urllib.parse

import psutil

from config import BASE_DIR, settings

SPOTIFY_ALIAS = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\Spotify.exe")  # Store app
SPOTIFY_CLASSIC = os.path.expandvars(r"%APPDATA%\Spotify\Spotify.exe")  # spotify.com installer
ACCESSIBILITY_FLAG = "--force-renderer-accessibility"
IDLE_TITLES = {"spotify", "spotify free", "spotify premium"}

_api_client = None


# ------------------------------------------------------------------ app control
def _exe() -> str | None:
    for path in (SPOTIFY_ALIAS, SPOTIFY_CLASSIC):
        if os.path.exists(path):
            return path
    return None


def _running() -> bool:
    return any((p.info["name"] or "").lower() == "spotify.exe" for p in psutil.process_iter(["name"]))


def _window():
    """The main Spotify window as a pywinauto UIA wrapper, or None."""
    from pywinauto import Desktop

    for w in Desktop(backend="uia").windows():
        try:
            if (w.element_info.class_name == "Chrome_WidgetWin_1" and w.window_text()
                    and psutil.Process(w.element_info.process_id).name().lower() == "spotify.exe"):
                return w
        except (psutil.Error, OSError):
            continue
    return None


def _buttons(win) -> list:
    try:
        return win.descendants(control_type="Button")
    except Exception:
        return []


def _wait_window(timeout: float = 25):
    end = time.time() + timeout
    while time.time() < end:
        win = _window()
        if win is not None:
            return win
        time.sleep(0.5)
    return None


def _launch(uri: str = "") -> None:
    exe = _exe()
    if exe is None:
        raise RuntimeError("Spotify doesn't seem to be installed. Install it from the Microsoft Store.")
    args = [exe, ACCESSIBILITY_FLAG]
    if uri:
        args.append(f"--uri={uri}")
    subprocess.Popen(args, close_fds=True)


def _restart(uri: str = "") -> None:
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() == "spotify.exe":
            try:
                p.kill()
            except psutil.Error:
                pass
    psutil.wait_procs([p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "spotify.exe"],
                      timeout=5)
    _launch(uri)


def _accessible(win, wait: float = 6) -> bool:
    """True once Spotify exposes its controls (only when started with the accessibility flag)."""
    end = time.time() + wait
    while time.time() < end:
        if len(_buttons(win)) > 20:
            return True
        time.sleep(0.5)
    return False


def open_spotify(uri: str = ""):
    """Bring Spotify up with its controls exposed, optionally at a spotify: URI. Returns the window."""
    if not _running():
        _launch(uri)
        win = _wait_window()
    else:
        win = _window()
        if win is None or not _accessible(win, wait=5):
            # Started without the accessibility flag (e.g. by you or at login): restart it once.
            _restart(uri)
            time.sleep(2)
            win = _wait_window()
        elif uri:
            os.startfile(uri)  # navigate the running app
    if win is None:
        raise RuntimeError("Spotify didn't open. Try opening it once yourself, then ask again.")
    if not _accessible(win, wait=15):
        raise RuntimeError("Spotify opened but its controls aren't readable yet. Try again in a moment.")
    return win


def _playing_title(win) -> str | None:
    title = (win.window_text() or "").strip()
    return None if title.lower() in IDLE_TITLES else title


VARIANT_WORDS = {"acoustic", "remix", "live", "instrumental", "slowed", "reverb", "sped", "karaoke",
                 "cover", "ringtone", "analysis", "lofi", "nightcore", "8d", "marimba", "mix", "edit"}


MIN_SCORE = 0.5  # at least half of a result's title words must be in the request


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _score(label: str, query_words: set[str]) -> float:
    """How well a result title matches the request (1.0 = every title word was asked for)."""
    words = _words(label)
    if not words:
        return 0.0
    overlap = sum(w in query_words for w in words) / len(words)
    if overlap == 0:
        return 0.0
    unrequested_variants = {w for w in words if w in VARIANT_WORDS and w not in query_words}
    return overlap - 0.5 * len(unrequested_variants)


def _best_play_button(win, query: str, deadline: float):
    """Wait for search results that match the query, then return the best match's Play button."""
    query_words = set(_words(query))
    history: list[list[str]] = []
    while time.time() < deadline:
        buttons = [b for b in _buttons(win) if b.window_text().startswith("Play ")][:15]
        names = [b.window_text() for b in buttons]
        scored = [(_score(n[5:], query_words), -i, b) for i, (n, b) in enumerate(zip(names, buttons))]
        relevant = [x for x in scored if x[0] >= MIN_SCORE]
        history = (history + [names])[-3:]
        # Results must match the query (so not the Home page or an old search) and have stopped
        # changing for a second.
        if relevant and len(history) == 3 and history[0] == history[1] == history[2]:
            return max(relevant, key=lambda x: (x[0], x[1]))[2]
        time.sleep(0.5)
    return None


def _play_with_app(query: str) -> str:
    win = open_spotify("spotify:search:" + urllib.parse.quote(query))
    label = None
    for attempt in range(2):  # one retry if playback doesn't start
        button = _best_play_button(win, query, deadline=time.time() + 15)
        if button is None:
            break
        label = button.window_text()[len("Play "):]
        try:
            button.invoke()
        except Exception:
            button.click_input()
        for _ in range(12):  # confirm from the window title
            time.sleep(0.5)
            title = _playing_title(win)
            if title:
                return f"Now playing on Spotify: {title}."
    if label is None:
        return f"Opened Spotify search for '{query}', but couldn't find a matching song to play."
    return f"Pressed play on '{label}' in Spotify, but couldn't confirm it started."


def _player_buttons(win):
    """(previous, play/pause, next) buttons from Spotify's player bar."""
    buttons = _buttons(win)
    names = [b.window_text() for b in buttons]
    if "Previous" not in names:
        return None
    i = names.index("Previous")
    return buttons[i], buttons[i + 1], buttons[i + 2]


def _control_with_app(action: str) -> str:
    if action not in ("pause", "resume", "next", "previous"):
        return f"'{action}' needs Spotify Premium with API keys. Use media_control for system volume."
    win = _window() if _running() else None
    if win is None:
        return "Spotify isn't open."
    # Never restart Spotify here: that would stop whatever is playing.
    controls = _player_buttons(win) if _accessible(win, wait=5) else None
    if controls is None:
        from app_tools import media_control  # fallback: system media keys
        key = {"pause": "play_pause", "resume": "play_pause", "next": "next", "previous": "previous"}[action]
        media_control(key)
        return f"Sent {action} to the media player."
    previous, toggle, nxt = controls
    playing = bool(_playing_title(win))
    if action == "pause" and not playing:
        return "Spotify is already paused."
    if action == "resume" and playing:
        return "Spotify is already playing."
    {"pause": toggle, "resume": toggle, "next": nxt, "previous": previous}[action].invoke()
    time.sleep(1.2)
    title = _playing_title(win)
    if action == "pause":
        return "Spotify paused." if not title else "Tried to pause, but Spotify still seems to be playing."
    return _describe_title(title, "Now playing") if title else f"Spotify: {action} done."


# ------------------------------------------------------------------ Web API (Premium)
def _api_configured() -> bool:
    return bool(settings.spotify_client_id and settings.spotify_client_secret)


def _api():
    global _api_client
    if _api_client is None:
        import spotipy
        from spotipy.oauth2 import SpotifyOAuth

        _api_client = spotipy.Spotify(auth_manager=SpotifyOAuth(
            client_id=settings.spotify_client_id,
            client_secret=settings.spotify_client_secret,
            redirect_uri=settings.spotify_redirect_uri,
            scope="user-modify-playback-state user-read-playback-state",
            cache_path=str(BASE_DIR / ".spotify_token"),
            open_browser=True,
        ))
    return _api_client


def _api_device(sp) -> str:
    for attempt in range(12):
        devices = sp.devices().get("devices", [])
        if devices:
            computer = [d for d in devices if d.get("type") == "Computer"]
            return (computer or devices)[0]["id"]
        if attempt == 0 and not _running():
            _launch()
        time.sleep(1.5)
    raise RuntimeError("Spotify didn't show up as a device.")


def _play_with_api(query: str, kind: str) -> str:
    sp = _api()
    items = sp.search(q=query, type=kind, limit=1).get(f"{kind}s", {}).get("items", [])
    if not items:
        return f"Nothing found on Spotify for '{query}'."
    item = items[0]
    device = _api_device(sp)
    if kind == "track":
        sp.start_playback(device_id=device, uris=[item["uri"]])
        artists = ", ".join(a["name"] for a in item.get("artists", []))
        return f"Now playing on Spotify: {artists} - {item['name']}."
    sp.start_playback(device_id=device, context_uri=item["uri"])
    return f"Playing the {kind} '{item['name']}' on Spotify."


# ------------------------------------------------------------------ tools
def play(query: str, kind: str = "track") -> str:
    if _api_configured():
        try:
            return _play_with_api(query, kind)
        except Exception as e:  # e.g. 403 when the account isn't Premium
            print(f"Spotify API failed ({e}); using the app instead.")
    # In the app, the search's top result decides; adding the kind word helps it pick right.
    search = query if kind == "track" else f"{query} {kind}"
    return _play_with_app(search)


def control(action: str, volume: int = 50) -> str:
    if not _api_configured():
        return _control_with_app(action)
    sp = _api()
    if action == "pause":
        sp.pause_playback()
    elif action == "resume":
        sp.start_playback(device_id=_api_device(sp))
    elif action == "next":
        sp.next_track()
    elif action == "previous":
        sp.previous_track()
    elif action == "volume":
        sp.volume(max(0, min(int(volume), 100)))
    elif action == "shuffle_on":
        sp.shuffle(True)
    elif action == "shuffle_off":
        sp.shuffle(False)
    return f"Spotify: {action.replace('_', ' ')} done."


def _describe_title(title: str, prefix: str) -> str:
    """Spotify's window shows "Artist - Song" for music; anything else (Spotify Free) is an advert."""
    if " - " in title:
        return f"{prefix}: {title}."
    return f"An ad is playing right now ({title}); your music continues after it."


def now_playing() -> str:
    if _api_configured():
        try:
            current = _api().current_playback()
            if current and current.get("item"):
                item = current["item"]
                artists = ", ".join(a["name"] for a in item.get("artists", []))
                state = "Playing" if current.get("is_playing") else "Paused"
                return f"{state}: {artists} - {item['name']}."
        except Exception:
            pass
    win = _window() if _running() else None
    if win is None:
        return "Spotify isn't open."
    title = _playing_title(win)
    return _describe_title(title, "Playing") if title else "Spotify is open but nothing is playing."
