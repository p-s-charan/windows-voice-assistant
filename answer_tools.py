"""Answer questions out loud, looking things up on the web when they need current information.

Uses Groq's built-in web search (the "browser_search" tool of the gpt-oss models). It runs on Groq's
side, so nothing opens on the screen: Jarvis just speaks the answer. Runs on the smaller model by
default because a search uses ~5k tokens and the small model has its own free allowance.
"""
import os
import re

import groq

import config
import location
from secret_guard import redact

SEARCH_MODEL_DEFAULT = "openai/gpt-oss-20b"

_client = None
_client_version = -1

PROMPT = """You are Jarvis, a voice assistant. Answer the user's question using a web search for
up-to-date facts. Today is {today}.
Reply in 1-4 short spoken sentences: the direct answer first, then one useful detail.
No links, no citations, no markdown, no lists. Say numbers the way you'd say them out loud.
Use only metric units (degrees Celsius, never Fahrenheit; kilometres) and rupees unless asked otherwise.
Prefer the most recent result; mention its date when the answer depends on when it happened.
If the search doesn't settle it, say what you found and that it may be out of date.
{where}"""

WHERE_KNOWN = """The user is at: {place}. For anything local (weather, time, news, prices, traffic, events,
"near me", "where am I") use that place unless they name another one. Name the specific town or
neighbourhood (not just the district or state) in your answer."""
WHERE_UNKNOWN = """The user's location is unknown. If the question depends on where they are and they
didn't name a place, don't guess a country or city: say you don't know where they are and ask them to
tell you their city (or set MY_LOCATION in the .env file)."""


def _groq() -> groq.Groq:
    global _client, _client_version
    config.reload_env_if_changed()
    if _client is None or _client_version != config.env_version:
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            raise ValueError("No Groq key in .env (GROQ_API_KEY), so I can't look that up.")
        _client = groq.Groq(api_key=key, timeout=45, max_retries=1)
        _client_version = config.env_version
    return _client


def clean_spoken(text: str) -> str:
    text = re.sub(r"【[^】]*】", "", text)                  # search citations like 【1†L3-L6】
    text = re.sub(r"\[\d+\]|\(\s*source[^)]*\)", "", text, flags=re.I)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[   ]", " ", text)      # odd Unicode spaces
    text = re.sub(r"\*\*|__|`|^#+\s*", "", text, flags=re.M)
    text = re.sub(r"(?m)^\s*[-*•]\s+", "", text)
    text = re.sub(r"\s+([.,!?])", r"\1", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def look_up(question: str) -> str:
    import time
    question = (question or "").strip()
    if not question:
        raise ValueError("No question to look up.")
    model = os.getenv("GROQ_SEARCH_MODEL", "").strip() or SEARCH_MODEL_DEFAULT
    request = dict(
        model=model,
        temperature=0.3,
        max_tokens=900,
        reasoning_effort="low",
        tools=[{"type": "browser_search"}],
        tool_choice="required",  # always really search; never answer live questions from memory
        messages=[{"role": "system", "content": PROMPT.format(
                      today=time.strftime("%A, %d %B %Y"),
                      where=WHERE_KNOWN.format(place=place) if (place := location.current()) else WHERE_UNKNOWN)},
                  {"role": "user", "content": question}],
    )
    for attempt in range(3):
        try:
            reply = _groq().chat.completions.create(**request)
            break
        except groq.RateLimitError as e:
            # Free tier: ~8000 tokens a minute, and one search uses most of that. Short waits are fine.
            match = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(e))
            wait = (int(match.group(1) or 0) * 60 + float(match.group(2))) if match else 99
            if attempt == 2 or wait > 25 or "per day" in str(e):
                raise RuntimeError("The free web-search allowance is used up for now; ask me again in a "
                                   "minute (or tomorrow if it's the daily limit).") from None
            time.sleep(wait + 0.5)
    text = clean_spoken(reply.choices[0].message.content or "")
    return redact(text) or "I searched but couldn't find a clear answer to that."
