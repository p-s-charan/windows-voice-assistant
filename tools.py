"""Tool definitions sent to the AI (Groq), and the dispatcher that runs them locally."""
import answer_tools
import app_tools
import screen_tools
import mail_tools
import spotify_tools


def _tool(name: str, description: str, properties: dict | None = None) -> dict:
    properties = properties or {}
    return {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": list(properties)},
    }


STR = {"type": "string"}

TOOLS = [
    _tool("open_app", "Open an installed app by its common name (e.g. 'chrome', 'whatsapp', 'vs code').",
          {"name": STR}),
    _tool("close_app", "Close a running application by its common name.", {"name": STR}),
    _tool("play_spotify", "Play a song/album/artist/playlist in Spotify (opens it itself).",
          {"query": {**STR, "description": "e.g. 'Blinding Lights The Weeknd'"},
           "kind": {"type": "string", "enum": ["track", "album", "artist", "playlist"]}}),
    _tool("spotify_control", "Control Spotify playback; 'volume' (0-100) only for action='volume'.",
          {"action": {"type": "string",
                      "enum": ["pause", "resume", "next", "previous", "volume", "shuffle_on", "shuffle_off"]},
           "volume": {"type": "integer"}}),
    _tool("spotify_now_playing", "Say which song is currently playing on Spotify."),
    _tool("play_youtube", "Play the top YouTube result for a search in the web browser.", {"query": STR}),
    _tool("list_emails", "List inbox emails, newest first (sender, subject, date, tags, start of text). "
          "For checking, summarizing or searching mail, or finding an address. Read-only.",
          {"account": {"type": "string", "description": "Account name, or 'all'."},
           "count": {"type": "integer", "description": "1-30; 10-15 for a summary."},
           "filter": {"type": "string", "enum": ["important_unread", "unread", "important", "all"]},
           "days": {"type": "integer", "description": "Last N days; 0 = any time."},
           "search": {"type": "string", "description": "Gmail search, e.g. 'from:priya'; '' = none."}}),
    _tool("read_email", "Read one email in full, by its id from list_emails (like 'personal:1234').",
          {"email_id": STR}),
    _tool("find_contact", "Find someone's email address by name (saved contacts, then sent and received mail).",
          {"name": STR}),
    _tool("send_email", "Write an email and show it to the user, who edits it and clicks Send, Save as draft or "
          "Don't send. Comma-separated addresses; cc '' for none; from_account '' for the default. For a reply, "
          "give reply_to_id (the id from list_emails) and the account, recipient and subject are filled in; "
          "otherwise reply_to_id ''.",
          {"to": STR, "subject": STR, "body": STR, "cc": STR, "from_account": STR, "reply_to_id": STR}),
    _tool("open_website", "Open a website in the default browser.", {"url": STR}),
    _tool("web_search", "Open Google results in the browser. ONLY when the user explicitly asks to search/google "
          "something or to see results in the browser, never to answer a question.", {"query": STR}),
    _tool("look_up", "Answer a question out loud using a live web search (nothing opens on screen). For "
          "current info: news, weather, scores, prices, dates of events, recent releases, anything that changes.",
          {"question": {**STR, "description": "The question, complete and self-contained."}}),
    _tool("type_text", "Type text into the currently focused window (after opening an app).", {"text": STR}),
    _tool("press_keys", "Press a key or shortcut in the focused window, e.g. 'enter', 'ctrl+s', 'alt+tab', "
          "'ctrl+n'.", {"keys": STR}),
    _tool("media_control", "Press a system media/volume key; 'times' repeats it.",
          {"action": {"type": "string",
                      "enum": ["play_pause", "next", "previous", "volume_up", "volume_down", "mute"]},
           "times": {"type": "integer"}}),
    _tool("wait", "Wait a few seconds (max 10), e.g. for an app to finish opening.",
          {"seconds": {"type": "number"}}),
    _tool("current_datetime", "Get the current local date and time."),
    _tool("lock_pc", "Lock the computer."),
    _tool("explain_screen", "Look at the user's screen right now and explain it. Use for 'explain this', "
          "'what's on my screen', 'what does this error mean', 'help me with this page'.",
          {"question": {**STR, "description": "What the user wants to know, in their words."}}),
]

HANDLERS = {
    "open_app": app_tools.open_app,
    "close_app": app_tools.close_app,
    "play_spotify": spotify_tools.play,
    "spotify_control": spotify_tools.control,
    "spotify_now_playing": spotify_tools.now_playing,
    "play_youtube": app_tools.play_youtube,
    "list_emails": mail_tools.list_emails,
    "read_email": mail_tools.read_email,
    "send_email": mail_tools.send_email,
    "find_contact": mail_tools.find_contact,
    "open_website": app_tools.open_website,
    "web_search": app_tools.web_search,
    "look_up": answer_tools.look_up,
    "type_text": app_tools.type_text,
    "press_keys": app_tools.press_keys,
    "media_control": app_tools.media_control,
    "wait": app_tools.wait,
    "current_datetime": app_tools.current_datetime,
    "lock_pc": app_tools.lock_pc,
    "explain_screen": screen_tools.explain_screen,
}

assert set(HANDLERS) == {t["name"] for t in TOOLS}

# Tool list in the OpenAI / Groq "function" format.
LLM_TOOLS = [
    {"type": "function", "function": {
        "name": t["name"],
        "description": t["description"],
        "parameters": t["parameters"] if t["parameters"]["properties"] else {"type": "object", "properties": {}},
    }}
    for t in TOOLS
]


def run_tool(name: str, tool_input: dict) -> str:
    handler = HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool {name}")
    # Smaller models sometimes send junk like {"": ""} to tools that take no arguments: drop it.
    tool_input = {k: v for k, v in (tool_input or {}).items() if isinstance(k, str) and k.strip()}
    return str(handler(**tool_input))
