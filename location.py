"""Where the user is, for local questions ("weather today", "petrol price", "news near me").

1. MY_LOCATION in .env (e.g. "Hyderabad, India") - always used when set.
2. Otherwise Windows location services, if they are on (Settings > Privacy & security > Location).
   Read in the background, cached for 5 minutes. Only coordinates, kept in memory, never saved.
Only sent to Groq as part of a web look-up, so the search is about your place.
"""
import os
import subprocess
import threading
import time

import config

CACHE_SECONDS = 5 * 60  # re-read often so it follows you when you travel
_cached: tuple[float, str] = (0.0, "")
_lock = threading.Lock()
_refreshing = False

_PS = r"""
Add-Type -AssemblyName System.Device
$w = New-Object System.Device.Location.GeoCoordinateWatcher([System.Device.Location.GeoPositionAccuracy]::High)
[void]$w.TryStart($false, [TimeSpan]::FromSeconds(10))
for ($i = 0; $i -lt 20 -and $w.Position.Location.IsUnknown; $i++) { Start-Sleep -Milliseconds 500 }
$c = $w.Position.Location
if (-not $c.IsUnknown) { "{0:F4},{1:F4},{2:F0}" -f $c.Latitude, $c.Longitude, $c.HorizontalAccuracy }
$w.Stop()
"""


def _from_windows() -> str:
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
                             capture_output=True, text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    if "," not in out:
        return ""
    parts = out.splitlines()[-1].split(",")
    lat, lon = parts[0], parts[1]
    accuracy = f", accurate to about {parts[2]} m" if len(parts) > 2 and parts[2].isdigit() else ""
    return (f"GPS coordinates {lat}, {lon}{accuracy} (from the laptop's Wi-Fi location). Work out the exact "
            "town and neighbourhood at these coordinates")


def _refresh() -> None:
    global _cached, _refreshing
    try:
        found = _from_windows()
        with _lock:
            _cached = (time.monotonic(), found)
    finally:
        _refreshing = False


def warm_up() -> None:
    """Start reading Windows location in the background (call once at startup)."""
    global _refreshing
    config.reload_env_if_changed()
    if os.getenv("MY_LOCATION", "").strip() or _refreshing:
        return
    _refreshing = True
    threading.Thread(target=_refresh, name="location", daemon=True).start()


def current(wait: float = 6.0) -> str:
    """The user's location as text, or '' if unknown."""
    config.reload_env_if_changed()
    manual = os.getenv("MY_LOCATION", "").strip()
    if manual:
        return manual
    with _lock:
        stamp, found = _cached
    if stamp and time.monotonic() - stamp < CACHE_SECONDS:
        return found
    warm_up()
    deadline = time.monotonic() + wait
    while _refreshing and time.monotonic() < deadline:
        time.sleep(0.2)
    with _lock:
        return _cached[1]
