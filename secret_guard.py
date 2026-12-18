"""Keeps passwords and API keys out of everything the assistant prints, says or sends to the AI (Groq).

Every secret is read from .env (any variable whose name contains PASSWORD, KEY, SECRET or TOKEN).
install() wraps the console so that even an unexpected error message or traceback has those values
replaced by [hidden]. redact() does the same for text shown in the window, spoken aloud, or
returned to the AI as a tool result.
"""
import os
import re
import sys

SECRET_NAME = re.compile(r"PASSWORD|API_KEY|_KEY$|SECRET|TOKEN", re.IGNORECASE)
MASK = "[hidden]"


def _secret_values() -> list[str]:
    values = set()
    for name, value in os.environ.items():
        value = (value or "").strip()
        if SECRET_NAME.search(name) and len(value) >= 6:
            values.add(value)
            values.add(value.replace(" ", ""))  # app passwords are often written with spaces
    return sorted((v for v in values if len(v) >= 6), key=len, reverse=True)


def redact(text) -> str:
    text = str(text)
    for secret in _secret_values():
        if secret in text:
            text = text.replace(secret, MASK)
    # Anything that still looks like a credential in a URL or header.
    text = re.sub(r"(?i)((?:api[_-]?key|key|password|passwd|token)=)[^&\s'\"]+", r"\1" + MASK, text)
    return text


class _RedactingStream:
    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        return self._stream.write(redact(text))

    def __getattr__(self, name):  # flush, encoding, isatty, ...
        return getattr(self._stream, name)


def install() -> None:
    """Redact secrets from everything written to the console (prints, warnings, tracebacks)."""
    for stream in (sys.stdout, sys.stderr):  # emoji in an email subject must never crash a print
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    if not isinstance(sys.stdout, _RedactingStream) and sys.stdout is not None:
        sys.stdout = _RedactingStream(sys.stdout)
    if not isinstance(sys.stderr, _RedactingStream) and sys.stderr is not None:
        sys.stderr = _RedactingStream(sys.stderr)
