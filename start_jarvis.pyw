"""Start Jarvis quietly in the background (no terminal window). Used by the Windows login shortcut.

Everything Jarvis would print goes to logs\\jarvis.log instead (the previous run's log is kept as
logs\\jarvis.previous.log). Quit with Ctrl+Alt+Shift+Q as usual.
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.chdir(HERE)
sys.path.insert(0, str(HERE))

logs = HERE / "logs"
logs.mkdir(exist_ok=True)
log = logs / "jarvis.log"
mode = "w"
try:
    if log.exists():
        log.replace(logs / "jarvis.previous.log")
except OSError:  # the log is open: Jarvis is already running, and main() below will say so and stop
    mode = "a"
sys.stdout = sys.stderr = open(log, mode, encoding="utf-8", buffering=1)  # line by line, like -u

# At login, wait quietly in the background instead of popping the window open
# (Ctrl+Space or "Jarvis" opens it). Set SHOW_ON_START here only; .env is left as it is.
os.environ.setdefault("SHOW_ON_START", "false")

import assistant  # noqa: E402

assistant.main()
