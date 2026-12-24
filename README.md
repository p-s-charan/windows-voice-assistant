# Jarvis: a voice assistant for your Windows laptop

Press **Ctrl+Space** and a dark command bar pops up. Type a command and press Enter, or click the
microphone and say it. the AI does it:

- "Summarize my unread emails"
- "Open Spotify and play Shape of You"
- "Send an email to Rahul saying I'll be late to the meeting tomorrow"
- "Open notepad and write a shopping list with milk, eggs and bread"
- "Play lo-fi beats on YouTube", "next song", "volume up", "close chrome", "lock my PC"

Groq (free; `openai/gpt-oss-120b` by default) works out what you mean and calls local tools. Every email is shown
on screen for you to approve before it is sent.

## Setup

1. **Install** (already done in `.venv` if Claude Code set this up):
   ```powershell
   python -m venv .venv
   ```
   ```powershell
   .venv\Scripts\pip install -r requirements.txt
   ```

2. **Groq key** (free, no card): create one at https://console.groq.com/keys, then run
   `.venv\Scripts\python set_app_password.py` and paste it into the Groq box. Check it with `.venv\Scripts\python check_groq.py`.
   The free tier has per-minute and per-day limits; if you hit one the assistant says so.

3. **Config**: copy `.env.example` to `.env` and fill it in.
   - **Email (one or more Gmail accounts)**: for each account, turn on 2-Step Verification and
     create an App Password at https://myaccount.google.com/apppasswords, then fill in a numbered
     block in `.env` (`EMAIL_1_NAME=personal`, `EMAIL_1_ADDRESS=...`, `EMAIL_1_APP_PASSWORD=...`,
     then `EMAIL_2_...`, up to 9). The NAME is what you call it out loud: "check my college mail".
     Without naming one, the assistant checks all accounts at once. Account 1 is the default for
     sending; replies go out from the account the email arrived in. Check the logins with
     `.venv\Scripts\python check_email.py`.
   - **Spotify** works with a **free account** out of the box: the assistant starts the Spotify
     app with its accessibility switch on, searches, presses Play on the best-matching result and
     checks the window title to confirm it's playing. If Spotify was already open the normal way,
     it restarts it once (takes a few seconds). Say the artist too for the right version
     ("play Perfect by Ed Sheeran").
   - **Spotify Premium** (optional, more reliable): create an app at
     https://developer.spotify.com/dashboard, add redirect URI `http://127.0.0.1:8888/callback`,
     and paste the client ID and secret. The first time you play a song a browser window asks you
     to approve access. If the API ever refuses, it falls back to controlling the app.

4. **Contacts** (optional): copy `contacts.example.json` to `contacts.json` so you can say
   "email mom". Unknown names are looked up in your recent mail.

## Run

```powershell
.venv\Scripts\python assistant.py
```

- **Ctrl+Space** opens the command bar (press it again, or Esc, or click elsewhere, to hide it).
- Type a command and press **Enter**, or click the **microphone**, wait for the beep, and speak.
- The reply shows under the search bar and is read aloud (`SPEAK_REPLIES=false` to keep it quiet).
- Quit with **Ctrl+Alt+Shift+Q**, or Ctrl+C in the console window.

### About Ctrl+Space

The window pops up once at startup (`SHOW_ON_START=false` to turn that off), and the console prints
`[hotkey] ctrl+space pressed` every time the shortcut is caught, so you can see it working.

Ctrl+Space is registered as a Windows global hotkey, so it works over any app (including ones
running as administrator) and other apps no longer receive it, e.g. VS Code autocomplete. If
another program already owns it, the console says so and the assistant falls back to a keyboard
hook; if it still doesn't open, choose another combo, e.g. `HOTKEY=ctrl+alt+j`.

### Start automatically at login

From the project folder, run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install_startup.ps1
```

It adds a `Jarvis` shortcut to your Windows Startup folder (wherever this project lives) and starts
Jarvis in the background. Output goes to `logs\jarvis.log`. To undo it, press Win+R, type
`shell:startup` and delete `Jarvis.lnk`.

## Natural voice (optional, ElevenLabs)

Put an ElevenLabs API key (with Text to Speech access) in `ELEVENLABS_API_KEY` in `.env` and replies are
spoken in a natural voice. Free plans can only use ElevenLabs' default voices, so a Voice Library
voice falls back to "George". With no key, no credits left or no internet, the Windows voice is used.

## Explain my screen

Say or type "explain this", "what's on my screen" or "what does this error mean". Jarvis hides its own
window for a moment, takes a screenshot of the main screen and asks Groq's image model
(`GROQ_VISION_MODEL`, default `qwen/qwen3.8-27b`) to explain it. The screenshot is sent to Groq only
when you ask, and is never saved. Close anything private (passwords, bank pages) before asking.

## Microphone trouble

- If the window says the microphone isn't picking up any sound, it is muted: press the mic mute key
  (F4 on most Lenovo laptops) or check Settings > System > Sound > Input. The console also prints
  `[mic] ...` when the mic goes silent and when sound comes back.
- Quiet voices are fine: Jarvis measures the room's noise each time and boosts soft recordings
  before transcribing them.
- To use a headset instead of the laptop mic, set `MIC_DEVICE=` in .env to part of its name.

## Wake word: say "Jarvis"

Say "Jarvis", wait for the beep, then your command, or say it in one go: "Jarvis, play Believer".
Listening for the name happens offline with Vosk (model in `models/vosk-model-small-en-us-0.15`);
audio only goes to Groq Whisper after Jarvis hears its name. It pauses while Jarvis is busy or
speaking. Settings in `.env`: `WAKE_WORD_ENABLED=false` turns it off; `WAKE_WORD_CONFIDENCE`
(0.5-0.95) is higher for fewer false starts.

## Microphone on/off switch

Turn the microphone off when you don't want Jarvis listening. While it's off, Jarvis lets go of
the mic completely (the Windows mic indicator goes away). Saying "Jarvis" does nothing, and the
mic button won't record. Typing in the popup still works.

- **Ctrl+Alt+Shift+M** turns it off and on (change it with `MIC_HOTKEY` in `.env`).
- **The tray icon** sits by the clock: cyan means listening, red with a slash means off.
  Left-click it to switch, or right-click it for Microphone on, Open Jarvis or Quit Jarvis.
- **Right-click the mic button** in the popup.
- **Say "Jarvis, turn off the microphone"** (or "stop listening"). It can't hear you while it's
  off, so turn it back on with the key or the tray icon.

Jarvis remembers your choice after a restart, in `jarvis_state.json`, which is never pushed to
GitHub.

## Files

| File | What it does |
|---|---|
| `assistant.py` | Hotkey, background worker and the AI tool-calling loop (Groq) |
| `tools.py` | Tool definitions sent to the AI, and the dispatcher |
| `mail_tools.py` | Read (IMAP, read-only) and send (SMTP) email |
| `app_tools.py` | Open/close apps, browser, YouTube, typing, media keys |
| `spotify_tools.py` | Spotify search and playback |
| `ui.py` | The dark command window (search bar, mic button, replies) |
| `voice.py` | Speech recognition and text-to-speech |

### Voice and everyday language

Your voice is transcribed by Groq's Whisper (much better with accents, background noise and names of
songs, artists and apps), falling back to Google's free recognizer if Groq is unavailable; set
`SPEECH_LANGUAGE` (e.g. `en-IN`) for that fallback. Talk normally: "put on something chill",
"skip this one", "it's too loud", "shut chrome", "anything new in my inbox?" all work, and misheard
words are corrected from context ("play lights blind" -> Blinding Lights).

Groq's free tier has per-minute and daily limits (enough for normal personal use); each command uses 2-3 requests. When the limit is
hit the assistant waits briefly and retries, or confirms the action from its own result.

Notes: voice commands are transcribed by Groq, and email
contents you ask about are sent to Groq to summarize. Check Groq's privacy policy for how it may
use what you send to improve its products. Conversation context resets after 5 minutes
idle, so you can follow up ("reply to the second one") within that time.

## Security

- **Secrets live only in `.env`**: email addresses, app passwords, the Groq key and the Spotify
  keys. No code file contains them. `.gitignore` excludes `.env` (and `.env.*` backups,
  `contacts.json`, the Spotify token and mic recordings), so `git add .` never picks them up.
  Only the empty template `.env.example` is meant to be shared.
- **Never printed**: `secret_guard.py` hides every password/key/token value from `.env` as
  `[hidden]` in the console, in error messages and tracebacks, in the window, in spoken replies,
  and in anything sent back to the AI. Account objects never show their password when printed.
- **Every email needs your click**: before anything is sent, a window shows From, To, Cc,
  Subject and the exact body (read-only). Only the **Send email** button sends. Enter, Esc,
  closing the window, **Don't send**, or no answer within 3 minutes all cancel. The AI can't
  skip this: the check is in the sending code itself, not in its instructions.
- Reading mail is read-only: nothing is marked as read, moved or deleted.
