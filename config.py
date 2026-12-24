"""Loads settings from the .env file next to this script."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
load_dotenv(ENV_FILE)
_env_mtime = ENV_FILE.stat().st_mtime if ENV_FILE.exists() else 0.0
env_version = 0  # goes up each time .env is reloaded


def reload_env_if_changed() -> bool:
    """Re-read .env if it was saved since we last read it (e.g. new app passwords). True if reloaded."""
    global _env_mtime, env_version
    try:
        mtime = ENV_FILE.stat().st_mtime
    except OSError:
        return False
    if mtime == _env_mtime:
        return False
    _env_mtime = mtime
    load_dotenv(ENV_FILE, override=True)
    env_version += 1
    return True

# Secrets live only in .env. From here on, nothing printed can show them.
import secret_guard  # noqa: E402

secret_guard.install()


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # Assistant
    hotkey: str = os.getenv("HOTKEY", "ctrl+space")
    # Turns the microphone on/off (wake word and mic button). Off = Jarvis can't hear anything.
    mic_hotkey: str = os.getenv("MIC_HOTKEY", "ctrl+alt+shift+m")
    # If True the hotkey is swallowed and never reaches the app you are in.
    suppress_hotkey: bool = _bool("SUPPRESS_HOTKEY", False)
    # Open the window once at startup, so you can see it is running.
    show_on_start: bool = _bool("SHOW_ON_START", True)
    assistant_name: str = os.getenv("ASSISTANT_NAME", "Jarvis")
    my_name: str = os.getenv("MY_NAME", "").strip()  # used to sign emails
    # Groq (free key from https://console.groq.com/keys)
    groq_api_key: str = field(default=os.getenv("GROQ_API_KEY", "").strip(), repr=False)
    model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
    transcribe_model: str = os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo").strip()
    # Language for the backup recognizer, e.g. en-US, en-IN, en-GB, hi-IN, te-IN.
    speech_language: str = os.getenv("SPEECH_LANGUAGE", "en-US")
    speak_replies: bool = _bool("SPEAK_REPLIES", True)

    # Spotify Web API (optional, needed for "play <song>" to start playback)
    spotify_client_id: str = os.getenv("SPOTIFY_CLIENT_ID", "")
    spotify_client_secret: str = field(default=os.getenv("SPOTIFY_CLIENT_SECRET", ""), repr=False)
    spotify_redirect_uri: str = os.getenv("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")


settings = Settings()


def load_contacts() -> dict[str, str]:
    """contacts.json maps names to email addresses, e.g. {"mom": "mom@example.com"}."""
    path = BASE_DIR / "contacts.json"
    if not path.exists():
        return {}
    try:
        return {k.lower(): v for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
    except (json.JSONDecodeError, AttributeError):
        return {}


@dataclass(frozen=True)
class EmailAccount:
    name: str          # what you call it: "personal", "college", "work"
    address: str
    password: str = field(repr=False)  # Gmail app password: never shown when printed
    imap_host: str = "imap.gmail.com"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465

    @property
    def is_gmail(self) -> bool:
        return "gmail" in self.imap_host.lower()


PLACEHOLDER_ADDRESSES = {"", "you@gmail.com", "your.address@gmail.com", "second.address@gmail.com"}


def load_email_accounts() -> list[EmailAccount]:
    """Accounts from .env: EMAIL_1_NAME / EMAIL_1_ADDRESS / EMAIL_1_APP_PASSWORD, then EMAIL_2_..., up to 9.
    (A single EMAIL_ADDRESS / EMAIL_APP_PASSWORD pair from older setups also works.)"""
    accounts = []
    for i in range(1, 10):
        address = os.getenv(f"EMAIL_{i}_ADDRESS", "").strip()
        password = os.getenv(f"EMAIL_{i}_APP_PASSWORD", "").replace(" ", "").strip()
        if address.lower() in PLACEHOLDER_ADDRESSES or not password:
            continue
        name = (os.getenv(f"EMAIL_{i}_NAME", "").strip() or address.split("@")[0]).lower()
        accounts.append(EmailAccount(
            name=name, address=address, password=password,
            imap_host=os.getenv(f"EMAIL_{i}_IMAP_HOST", "imap.gmail.com"),
            smtp_host=os.getenv(f"EMAIL_{i}_SMTP_HOST", "smtp.gmail.com"),
            smtp_port=int(os.getenv(f"EMAIL_{i}_SMTP_PORT", "465")),
        ))
    legacy = os.getenv("EMAIL_ADDRESS", "").strip()
    legacy_pw = os.getenv("EMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if legacy.lower() not in PLACEHOLDER_ADDRESSES and legacy_pw and all(a.address != legacy for a in accounts):
        accounts.append(EmailAccount(name=legacy.split("@")[0].lower(), address=legacy, password=legacy_pw,
                                     imap_host=os.getenv("IMAP_HOST", "imap.gmail.com"),
                                     smtp_host=os.getenv("SMTP_HOST", "smtp.gmail.com"),
                                     smtp_port=int(os.getenv("SMTP_PORT", "465"))))
    return accounts
