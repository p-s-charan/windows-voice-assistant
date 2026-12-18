"""Open/close Windows apps, browse the web, and drive the active window with the keyboard."""
import difflib
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

import keyboard
import psutil

# Spoken name -> something os.startfile understands (exe on PATH/App Paths, or a URI scheme).
KNOWN_APPS = {
    "spotify": "spotify:",
    "chrome": "chrome", "google chrome": "chrome",
    "edge": "msedge", "microsoft edge": "msedge", "browser": "msedge",
    "firefox": "firefox",
    "notepad": "notepad",
    "calculator": "calc",
    "paint": "mspaint",
    "file explorer": "explorer", "explorer": "explorer", "files": "explorer",
    "settings": "ms-settings:",
    "task manager": "taskmgr",
    "command prompt": "cmd", "cmd": "cmd",
    "terminal": "wt", "powershell": "powershell",
    "vs code": "code", "vscode": "code", "visual studio code": "code",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "outlook": "outlook",
    "whatsapp": "whatsapp:",
    "teams": "msteams:",
    "camera": "microsoft.windows.camera:",
    "mail": "outlookmail:",
    "store": "ms-windows-store:", "microsoft store": "ms-windows-store:",
    "clock": "ms-clock:", "alarms": "ms-clock:",
    "photos": "ms-photos:",
}

# Spoken name -> process name(s) for closing.
PROCESS_NAMES = {
    "chrome": ["chrome.exe"], "edge": ["msedge.exe"], "browser": ["msedge.exe"],
    "vs code": ["code.exe"], "vscode": ["code.exe"], "word": ["winword.exe"],
    "excel": ["excel.exe"], "powerpoint": ["powerpnt.exe"], "calculator": ["calculatorapp.exe"],
    "paint": ["mspaint.exe"], "whatsapp": ["whatsapp.exe", "whatsapp.root.exe"],
    "teams": ["ms-teams.exe", "teams.exe"], "settings": ["systemsettings.exe"],
    "task manager": ["taskmgr.exe"], "terminal": ["windowsterminal.exe"],
}
NEVER_CLOSE = {"explorer.exe", "python.exe", "pythonw.exe", "svchost.exe", "csrss.exe",
               "winlogon.exe", "lsass.exe", "services.exe", "dwm.exe", "system"}

_start_apps: dict[str, str] | None = None


def _installed_apps(refresh: bool = False) -> dict[str, str]:
    """Every app in the Start menu (desktop and Microsoft Store apps): lowercase name -> AppID."""
    global _start_apps
    if _start_apps is None or refresh:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-StartApps | ForEach-Object { $_.Name + [char]9 + $_.AppID }"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout
        _start_apps = {}
        for line in out.splitlines():
            name, _, app_id = line.partition("\t")
            if name and app_id:
                _start_apps.setdefault(name.strip().lower(), app_id.strip())
    return _start_apps


def _match_app(key: str, apps: dict[str, str]) -> str | None:
    if key in apps:
        return key
    starts = [n for n in apps if n.startswith(key)]
    if starts:
        return min(starts, key=len)
    contains = [n for n in apps if key in n]
    if contains:
        return min(contains, key=len)
    close = difflib.get_close_matches(key, apps.keys(), n=1, cutoff=0.7)
    return close[0] if close else None


def open_app(name: str) -> str:
    key = name.strip().lower()
    if key.endswith(" app"):
        key = key[:-4]

    if key == "spotify":  # start it so its buttons can be controlled
        import spotify_tools
        spotify_tools.open_spotify()
        return "Opened Spotify."

    if key in KNOWN_APPS and KNOWN_APPS[key].endswith(":"):  # settings pages and URI apps
        try:
            os.startfile(KNOWN_APPS[key])
            return f"Opened {name}."
        except OSError:
            pass

    for refresh in (False, True):  # refresh once in case the app was installed recently
        apps = _installed_apps(refresh)
        match = _match_app(key, apps) or _match_app(KNOWN_APPS.get(key, key), apps)
        if match:
            os.startfile(f"shell:AppsFolder\\{apps[match]}")
            return f"Opened {match.title()}."

    if key in KNOWN_APPS:
        try:
            os.startfile(KNOWN_APPS[key])
            return f"Opened {name}."
        except OSError:
            pass
    return f"Couldn't find an app called '{name}' on this PC."


def close_app(name: str) -> str:
    key = name.strip().lower()
    targets = set(PROCESS_NAMES.get(key, []))
    exe_guess = key.replace(" ", "") + ".exe"
    closed = []
    for proc in psutil.process_iter(["name", "pid"]):
        pname = (proc.info["name"] or "").lower()
        if pname in NEVER_CLOSE or proc.pid == os.getpid():
            continue
        if pname in targets or pname == exe_guess or (len(key) >= 4 and key.replace(" ", "") in pname):
            try:
                proc.terminate()
                closed.append(pname)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    if not closed:
        return f"No running app matching '{name}' was found."
    return f"Closed {name[:1].upper() + name[1:]}."


def open_website(url: str) -> str:
    if not re.match(r"^https?://", url):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url}."


def web_search(query: str) -> str:
    webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote_plus(query))
    return f"Searched the web for '{query}'."


def play_youtube(query: str) -> str:
    search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
    try:
        req = urllib.request.Request(search_url, headers={"User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", errors="ignore")
        video_id = re.search(r'"videoId":"([\w-]{11})"', html)
    except Exception:
        video_id = None
    if video_id:
        webbrowser.open(f"https://www.youtube.com/watch?v={video_id.group(1)}")
        return f"Playing the top YouTube result for '{query}'."
    webbrowser.open(search_url)
    return f"Opened YouTube search results for '{query}'."


def type_text(text: str) -> str:
    keyboard.write(text, delay=0.01)
    return "Typed the text into the active window."


def press_keys(keys: str) -> str:
    """keys like 'ctrl+s', 'enter', 'alt+tab', 'ctrl+shift+n'."""
    keyboard.send(keys)
    return f"Pressed {keys}."


MEDIA_KEYS = {
    "play_pause": "play/pause media", "next": "next track", "previous": "previous track",
    "volume_up": "volume up", "volume_down": "volume down", "mute": "volume mute",
}


def media_control(action: str, times: int = 1) -> str:
    key = MEDIA_KEYS[action]
    for _ in range(max(1, min(int(times or 1), 25))):
        keyboard.send(key)
        time.sleep(0.05)
    return f"Sent {action.replace('_', ' ')}."


def wait(seconds: float) -> str:
    time.sleep(max(0.0, min(float(seconds), 10.0)))
    return "Waited."


def current_datetime() -> str:
    return datetime.now().strftime("%A %d %B %Y, %I:%M %p")


def lock_pc() -> str:
    subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"], check=False)
    return "Locked the computer."
