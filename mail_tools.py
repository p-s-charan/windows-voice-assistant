"""Read mail over IMAP and send it over SMTP, for one or several Gmail accounts (app passwords).

Accounts come from .env (EMAIL_1_..., EMAIL_2_...). Email ids look like "personal:1234": the
account name, then the message's IMAP UID in that account."""
import email
import imaplib
import re
import smtplib
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from email.header import decode_header, make_header
from email.message import EmailMessage
from datetime import datetime, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape

import config
from config import EmailAccount, load_email_accounts, reload_env_if_changed
from voice import confirm_send, speak

LIST_BODY_CHARS = 700   # per email in list results (keeps AI requests small and fast)
MULTI_BODY_CHARS = 200  # per email when listing several accounts at once (fits free AI limits)
READ_BODY_CHARS = 8000  # when reading one email in full
PEEK_BYTES = 12000      # how much of each message body to download for a list

FILTERS = ("important_unread", "unread", "important", "all")
ACCOUNTS: list[EmailAccount] = load_email_accounts()
_accounts_version = config.env_version


def accounts() -> list[EmailAccount]:
    global ACCOUNTS, _accounts_version
    reload_env_if_changed()  # .env saved while running: pick up new addresses/passwords
    if _accounts_version != config.env_version:
        ACCOUNTS, _accounts_version = load_email_accounts(), config.env_version
    if not ACCOUNTS:
        raise RuntimeError("Email isn't set up yet. Fill in EMAIL_1_ADDRESS and EMAIL_1_APP_PASSWORD in the "
                           ".env file, then restart the assistant.")
    return ACCOUNTS


def _pick(name: str) -> list[EmailAccount]:
    """Accounts matching a spoken name ("college", "all", an address, or '' for all)."""
    all_accounts = accounts()
    key = (name or "all").strip().lower()
    if key in ("all", "every", "both", "any"):
        return all_accounts
    found = [a for a in all_accounts if key in (a.name, a.address.lower())]
    found = found or [a for a in all_accounts if key in a.name or key in a.address.lower()]
    if not found:
        names = ", ".join(f"{a.name} ({a.address})" for a in all_accounts)
        raise ValueError(f"No email account called '{name}'. Accounts: {names}.")
    return found


def _split_id(email_id: str) -> tuple[EmailAccount, bytes]:
    name, sep, uid = str(email_id).rpartition(":")
    if not sep:  # bare number: only unambiguous with one account
        if len(accounts()) > 1:
            raise ValueError("Email ids look like 'personal:1234'; use the id exactly as list_emails gave it.")
        return accounts()[0], str(email_id).encode()
    return _pick(name)[0], uid.encode()


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return re.sub(r"\s+", " ", str(make_header(decode_header(value)))).strip()
    except Exception:
        return value


def _clean_body(text: str) -> str:
    """Drop quoted replies, signatures and link noise so only the new message remains."""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if re.match(r"^(On .+ wrote:|-----Original Message-----|From: .+ Sent: .+)$", stripped):
            break
        if stripped in ("--", "-- "):  # signature delimiter
            break
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"https?://\S+", "[link]", text)
    text = re.sub(r"[=_\-*~#]{4,}", " ", text)  # divider lines (and nothing that looks like our headers)
    return re.sub(r"\s+", " ", text).strip()


def _body_text(msg: email.message.Message) -> str:
    plain, html = None, None
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() == "multipart" or part.get_content_disposition() == "attachment":
            continue
        try:
            payload = part.get_payload(decode=True)
        except Exception:
            continue
        if payload is None:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if part.get_content_type() == "text/plain" and plain is None:
            plain = text
        elif part.get_content_type() == "text/html" and html is None:
            html = text
    if plain is None and html:
        html = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", html)
        html = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", html)
        plain = unescape(re.sub(r"<[^>]+>", " ", html))
    return _clean_body(plain or "")


def _attachments(msg: email.message.Message) -> list[str]:
    return [_decode(part.get_filename()) for part in msg.walk()
            if part.get_content_disposition() == "attachment" and part.get_filename()]


KEEP_OPEN = 240  # seconds an idle Gmail connection is kept for follow-up questions
_POOL: dict[str, tuple] = {}  # address -> (connection, last used, password it logged in with)
_POOL_LOCK = threading.Lock()


def _close(conn: imaplib.IMAP4_SSL) -> None:
    """Log out in the background: Gmail can take seconds to answer LOGOUT."""
    def logout():
        try:
            conn.logout()
        except Exception:
            pass
    threading.Thread(target=logout, daemon=True).start()


def _borrow(acct: EmailAccount) -> imaplib.IMAP4_SSL:
    """A logged-in, read-only INBOX connection: reused if one is open and recent, else a new login."""
    with _POOL_LOCK:
        item = _POOL.pop(acct.address, None)
    if item:
        conn, used, password = item
        if password == acct.password and time.monotonic() - used < KEEP_OPEN:
            try:
                if conn.noop()[0] == "OK":
                    return conn
            except Exception:
                pass
        _close(conn)
    return _connect(acct)


def _give_back(acct: EmailAccount, conn: imaplib.IMAP4_SSL) -> None:
    with _POOL_LOCK:
        old = _POOL.pop(acct.address, None)
        _POOL[acct.address] = (conn, time.monotonic(), acct.password)
    if old:
        _close(old[0])


def _connect(acct: EmailAccount) -> imaplib.IMAP4_SSL:
    if acct.is_gmail and not (len(acct.password) == 16 and acct.password.isalpha()):
        raise RuntimeError(f"The password saved for {acct.address} isn't a Gmail app password (those are 16 "
                           "letters). Create one at myaccount.google.com/apppasswords and put it in .env.")
    conn = imaplib.IMAP4_SSL(acct.imap_host, timeout=20)
    try:
        conn.login(acct.address, acct.password)
    except imaplib.IMAP4.error as e:
        raise RuntimeError(f"Gmail refused the login for {acct.address}. Check that its app password in .env "
                           "is the 16-letter app password, not the normal password.") from e
    conn.select("INBOX", readonly=True)  # read-only: nothing is ever marked as read or changed
    return conn


def _search(conn: imaplib.IMAP4_SSL, acct: EmailAccount, filter: str, days: int, search: str) -> list[bytes]:
    days = max(0, int(days or 0))
    if acct.is_gmail:
        # Gmail's own search syntax: the same as the Gmail search box.
        terms = ["in:inbox"]
        if filter in ("important_unread", "important"):
            terms.append("is:important")
        if filter in ("important_unread", "unread"):
            terms.append("is:unread")
        if days:
            terms.append(f"newer_than:{days}d")
        if search:
            terms.append(search.replace('"', ""))
        typ, data = conn.uid("search", None, "X-GM-RAW", '"' + " ".join(terms) + '"')
    else:
        criteria = ["UNSEEN"] if "unread" in filter else ["ALL"]
        if days:
            since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
            criteria += ["SINCE", since]
        if search:
            criteria += ["TEXT", '"' + search.replace('"', "").replace("\\", "") + '"']
        typ, data = conn.uid("search", None, *criteria)
    if typ != "OK":
        raise RuntimeError("Mail search failed.")
    return data[0].split()


def _fetch(conn: imaplib.IMAP4_SSL, acct: EmailAccount, uid: bytes, full: bool) -> tuple[email.message.Message, set[str]] | None:
    """Download one message (only the first part of the body for lists) plus its flags/labels."""
    body = "BODY.PEEK[TEXT]" if full else f"BODY.PEEK[TEXT]<0.{PEEK_BYTES}>"
    items = f"(FLAGS {'X-GM-LABELS ' if acct.is_gmail else ''}BODY.PEEK[HEADER] {body})"
    typ, data = conn.uid("fetch", uid, items)
    if typ != "OK" or not data:
        return None
    meta, header, text = "", b"", b""
    for item in data:
        if isinstance(item, tuple):
            meta += item[0].decode(errors="replace")
            if "BODY[HEADER]" in item[0].decode(errors="replace"):
                header = item[1]
            else:
                text = item[1]
        elif isinstance(item, bytes):
            meta += item.decode(errors="replace")
    return _parse(meta, header, text)


def _parse(meta: str, header: bytes, text: bytes) -> tuple[email.message.Message, set[str]] | None:
    if not header:
        return None
    tags = set()
    if "\\Seen" not in meta:
        tags.add("Unread")
    if "\\Important" in meta:
        tags.add("Important")
    if "\\Starred" in meta or "\\Flagged" in meta:
        tags.add("Starred")
    return email.message_from_bytes(header + b"\r\n" + text), tags


def _fetch_many(conn: imaplib.IMAP4_SSL, acct: EmailAccount, uids: list[bytes]) -> dict[bytes, tuple]:
    """Download the start of many messages in ONE request (much faster than one round trip each)."""
    if not uids:
        return {}
    items = f"(UID FLAGS {'X-GM-LABELS ' if acct.is_gmail else ''}BODY.PEEK[HEADER] BODY.PEEK[TEXT]<0.{PEEK_BYTES}>)"
    typ, data = conn.uid("fetch", b",".join(uids), items)
    if typ != "OK" or not data:
        return {}
    results, groups, current = {}, [], None
    for item in data:
        if isinstance(item, tuple):
            head = item[0].decode(errors="replace")
            if re.match(r"\d+ \(", head):  # "<seq> (" starts a new message
                current = {"meta": "", "header": b"", "text": b""}
                groups.append(current)
            if current is None:
                continue
            current["meta"] += head
            if "BODY[HEADER]" in head:
                current["header"] = item[1]
            else:
                current["text"] = item[1]
        elif isinstance(item, bytes) and current is not None:
            current["meta"] += item.decode(errors="replace")
    for g in groups:
        m = re.search(r"UID (\d+)", g["meta"])
        parsed = _parse(g["meta"], g["header"], g["text"]) if m else None
        if parsed:
            results[m.group(1).encode()] = parsed
    return results


def _describe(email_id: str, msg: email.message.Message, tags: set[str], body_chars: int) -> str:
    try:
        date = parsedate_to_datetime(msg["Date"]).astimezone().strftime("%a %d %b %I:%M %p")
    except Exception:
        date = msg.get("Date", "")
    body = _body_text(msg)
    if len(body) > body_chars:
        body = body[:body_chars] + "..."
    lines = [f"[id {email_id}] {date}" + (f"  ({', '.join(sorted(tags))})" if tags else ""),
             f"From: {_decode(msg['From'])}",
             f"Subject: {_decode(msg['Subject']) or '(no subject)'}"]
    files = _attachments(msg)
    if files:
        lines.append("Attachments: " + ", ".join(files))
    if msg.get("List-Unsubscribe"):
        lines.append("(bulk mail / newsletter)")
    lines.append(body or "(no text)")
    return "\n".join(lines)


def _list_one(acct: EmailAccount, count: int, filter: str, days: int, search: str,
              body_chars: int = LIST_BODY_CHARS) -> str:
    header = f"=== {acct.name} ({acct.address}) ==="
    try:
        conn = _borrow(acct)
    except Exception as e:  # one broken account shouldn't hide the others
        return f"{header}\nCouldn't open this account: {e}"
    healthy = False
    try:
        uids = _search(conn, acct, filter, days, search)
        total = len(uids)
        uids = uids[-count:][::-1]  # newest first (Gmail UIDs grow with arrival)
        healthy = True
        if not uids:
            what = {"important_unread": "important unread", "unread": "unread", "important": "important"}.get(filter, "")
            window = f" from the last {days} day(s)" if days else ""
            return f"{header}\nNo {what} emails{window}" + (f" matching '{search}'" if search else "") + "."
        fetched_all = _fetch_many(conn, acct, uids)
        items = []
        for uid in uids:  # keep newest-first order
            fetched = fetched_all.get(uid) or _fetch(conn, acct, uid, full=False)
            if fetched:
                items.append(_describe(f"{acct.name}:{uid.decode()}", *fetched, body_chars))
        more = f" (newest {len(items)} of {total})" if total > len(items) else ""
        return f"{header}\n{len(items)} email(s), newest first{more}:\n\n" + "\n\n---\n\n".join(items)
    except Exception as e:
        healthy = False
        return f"{header}\nCouldn't read this account: {e}"
    finally:
        _give_back(acct, conn) if healthy else _close(conn)


def list_emails(account: str = "all", count: int = 10, filter: str = "all", days: int = 0,
                search: str = "", unread_only: bool = False) -> str:
    """List inbox emails, newest first, for one account or all of them (checked in parallel)."""
    if unread_only and filter == "all":
        filter = "unread"
    if filter not in FILTERS:
        filter = "all"
    count = max(1, min(int(count or 10), 30))
    chosen = _pick(account)
    # Every account gets the full count; previews are shorter when several are listed.
    body_chars = MULTI_BODY_CHARS if len(chosen) > 1 else LIST_BODY_CHARS
    if len(chosen) > 1:
        count = min(count, 10)  # per account; keeps one summary inside the AI's per-minute allowance
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        parts = list(pool.map(lambda a: _list_one(a, count, filter, days, search, body_chars), chosen))
    if filter == "important_unread" and all("\nNo important unread emails" in p for p in parts):
        # Nothing flagged important anywhere: show recent unread instead (saves the AI a second request).
        with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
            parts = list(pool.map(lambda a: _list_one(a, count, "unread", days, search, body_chars), chosen))
        return "Nothing is marked important, so here are the unread emails instead.\n\n" + "\n\n".join(parts)
    return "\n\n".join(parts)


def read_email(email_id: str) -> str:
    acct, uid = _split_id(email_id)
    conn = _borrow(acct)
    try:
        fetched = _fetch(conn, acct, uid, full=True)
    except Exception:
        _close(conn)
        raise
    _give_back(acct, conn)
    if fetched is None:
        return f"No email with id {email_id}."
    return f"Account: {acct.name} ({acct.address})\n" + _describe(email_id, *fetched, READ_BODY_CHARS)


def _special_folder(conn: imaplib.IMAP4_SSL, flag: str) -> str | None:
    """Gmail's real name for a special folder (\\Drafts, \\All, \\Sent): it depends on the language."""
    typ, data = conn.list()
    for line in data or []:
        text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
        if flag in text:
            match = re.search(r'"([^"]+)"\s*$', text) or re.search(r"(\S+)\s*$", text)
            if match:
                return match.group(1)
    return None


NO_REPLY = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon)|(alerts?|notifications?|notify)$", re.I)


def _is_no_reply(addr: str) -> bool:
    return bool(NO_REPLY.search(addr.split("@")[0]))


def _no_reply(addresses: str) -> list[str]:
    from email.utils import getaddresses
    return [addr for _, addr in getaddresses([addresses]) if addr and _is_no_reply(addr)]


def find_contact(name: str) -> str:
    """Email addresses for a person: saved contacts first, then people in recent mail (sent and received)."""
    from collections import Counter
    from config import load_contacts
    from email.utils import getaddresses

    key = name.strip().lower()
    if not key:
        raise ValueError("Give a name to look up.")
    saved = {n: a for n, a in load_contacts().items() if key in n or n in key}
    if saved:
        return "Saved contacts: " + "; ".join(f"{n}: {a}" for n, a in saved.items())

    words = [w for w in re.split(r"\W+", key) if len(w) > 1]
    hits: Counter = Counter()
    names: dict[str, str] = {}

    def search(acct: EmailAccount) -> None:
        conn = _connect_folder(acct, "\\All")
        try:
            query = " ".join(f"({w})" for w in words)
            typ, data = conn.uid("search", None, "X-GM-RAW", f'"{query}"') if acct.is_gmail else \
                conn.uid("search", None, "TEXT", f'"{key}"')
            uids = (data[0] or b"").split()[-40:] if typ == "OK" and data else []
            if not uids:
                return
            typ, data = conn.uid("fetch", b",".join(uids), "(BODY.PEEK[HEADER.FIELDS (FROM TO CC)])")
            for item in data or []:
                if not isinstance(item, tuple):
                    continue
                msg = email.message_from_bytes(item[1])
                for display, addr in getaddresses([_decode(msg.get(h, "")) for h in ("From", "To", "Cc")]):
                    addr = addr.lower()
                    if addr in (a.address.lower() for a in ACCOUNTS) or "@" not in addr:
                        continue
                    haystack = f"{display} {addr}".lower()
                    if all(w in haystack for w in words):
                        hits[addr] += 1
                        if display:
                            names[addr] = display
        finally:
            _close(conn)

    with ThreadPoolExecutor(max_workers=max(1, len(accounts()))) as pool:
        list(pool.map(search, accounts()))
    if not hits:
        return f"No one called '{name}' in saved contacts or recent mail. Ask the user for the address."
    best = [f"{names.get(a, '')} <{a}> (in {n} email(s))".strip()
            + (" [automated no-reply address: nobody reads mail sent here]" if _is_no_reply(a) else "")
            for a, n in hits.most_common(4)]
    note = " If more than one fits, ask the user which one." if len(best) > 1 else ""
    return "Found in your mail: " + "; ".join(best) + "." + note


def _connect_folder(acct: EmailAccount, flag: str) -> imaplib.IMAP4_SSL:
    """A fresh read-only connection to a special Gmail folder (falls back to INBOX)."""
    conn = _connect(acct)
    folder = _special_folder(conn, flag) if acct.is_gmail else None
    if folder:
        conn.select(f'"{folder}"', readonly=True)
    return conn


def _original(email_id: str) -> tuple[EmailAccount, email.message.Message]:
    acct, uid = _split_id(email_id)
    conn = _borrow(acct)
    try:
        typ, data = conn.uid("fetch", uid, "(BODY.PEEK[HEADER])")
    finally:
        _give_back(acct, conn)
    for item in data or []:
        if isinstance(item, tuple):
            return acct, email.message_from_bytes(item[1])
    raise ValueError(f"No email with id {email_id}.")


def _save_draft(acct: EmailAccount, msg: EmailMessage) -> str:
    conn = _connect(acct)
    try:
        folder = _special_folder(conn, "\\Drafts") or "Drafts"
        typ, _ = conn.append(f'"{folder}"', "(\\Draft)", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        if typ != "OK":
            raise RuntimeError("Gmail didn't accept the draft.")
        return folder
    finally:
        _close(conn)


MIN_BODY_WORDS = 60
_expanded: set = set()


def send_email(to: str, subject: str, body: str, cc: str = "", from_account: str = "",
               reply_to_id: str = "") -> str:
    """Draft an email, show it to the user, and send / save / drop it depending on the button they click."""
    from email.utils import formatdate, getaddresses, make_msgid

    # Formal emails of a decent length: send a too-short body back to the AI once to expand it.
    words = len(body.split())
    key = (to.strip().lower(), reply_to_id)
    if words < MIN_BODY_WORDS and key not in _expanded:
        _expanded.add(key)
        return (f"NOT SHOWN YET: the body is only {words} words. Rewrite it as a formal email of 80-130 words "
                "in 3-4 paragraphs. Add length ONLY with courteous, formal wording: state the purpose, restate "
                "the user's facts in full sentences, make the request or point clearly, offer to provide "
                "anything further, thank them. STRICT: do NOT add any reason, cause, time, date, amount, name, "
                "place or event the user did not say (no 'scheduling conflict', no clock times, no calendar "
                "dates); keep the user's own words like 'tomorrow' or 'yesterday' as they are. "
                "Then call send_email again with the new body.")
    _expanded.discard(key)

    # The AI sometimes writes odd Unicode spaces (e.g. "300\u202frupees"); mail them as normal spaces.
    subject, body = (re.sub(r"[\u00a0\u2007\u202f]", " ", t or "") for t in (subject, body))
    original = None
    if reply_to_id:  # a reply: same account, same Gmail conversation
        acct, original = _original(reply_to_id)
        if not to:
            to = _decode(original.get("Reply-To") or original.get("From", ""))
        if not subject:
            subject = _decode(original.get("Subject", ""))
        if subject and not subject.lower().startswith("re:"):
            subject = "Re: " + subject
    else:
        acct = _pick(from_account)[0] if from_account and from_account.lower() != "all" else accounts()[0]

    # Explicit approval, every time: the user sees (and may edit) the email, and only a click on
    # "Send email" sends it.
    speak("Here's the email. Check it, and click Send if it looks right.")
    unread_by_anyone = _no_reply(f"{to},{cc}")
    warning = (f"Heads up: {', '.join(unread_by_anyone)} looks like an automated no-reply address, so nobody "
               "may read this.") if unread_by_anyone else ""
    decision = confirm_send(f"{acct.address} ({acct.name})", to, cc, subject, body, warning)
    action = decision.get("action")
    if action not in ("send", "draft"):
        print("[email] Not sent: the user didn't approve it.")
        return ("The user clicked Don't send: the email was NOT sent and NOT saved as a draft. Just say it "
                "wasn't sent; don't retry unless they ask.")
    edited = any(decision[k] != v for k, v in (("to", to), ("cc", cc), ("subject", subject), ("body", body)))
    to, cc, subject, body = decision["to"], decision["cc"], decision["subject"], decision["body"]

    msg = EmailMessage()
    msg["From"] = acct.address
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=acct.address.split("@")[-1])
    if original is not None and original.get("Message-ID"):
        msg["In-Reply-To"] = original["Message-ID"]
        msg["References"] = (original.get("References", "") + " " + original["Message-ID"]).strip()
    msg.set_content(body)
    note = " The user edited it before approving." if edited else ""

    if action == "draft":
        folder = _save_draft(acct, msg)
        print(f"[email] Saved as a draft in {acct.address} ({folder}).")
        return f"Saved as a draft in {acct.name} ({acct.address}), not sent.{note}"

    print(f"[email] Approved by the user; sending to {to} from {acct.address}.")
    recipients = [addr for _, addr in getaddresses([to, cc]) if addr]
    with smtplib.SMTP_SSL(acct.smtp_host, acct.smtp_port, context=ssl.create_default_context(), timeout=30) as smtp:
        smtp.login(acct.address, acct.password)
        smtp.send_message(msg, to_addrs=recipients)
    return f"Email sent to {to} from {acct.address}.{note}"
