r"""Save Gmail app passwords into .env without opening the file:  .venv\Scripts\python set_app_password.py

A small window opens with one box per account: paste with Ctrl+V (you'll see dots), click Save and test.
(Add --terminal to type them in the terminal instead.) It checks that it's
a 16-letter app password, writes it to the right EMAIL_n_APP_PASSWORD line in .env, and tests the login.
The password is never printed and never stored anywhere except .env.
"""
import getpass
import imaplib
import re
from pathlib import Path

ENV = Path(__file__).with_name(".env")


def accounts_in_env(text: str) -> list[tuple[str, str, str]]:
    """(number, name, address) for each EMAIL_n block in .env."""
    found = []
    for n in range(1, 10):
        addr = re.search(rf"^EMAIL_{n}_ADDRESS=(.*)$", text, re.M)
        if addr and addr.group(1).strip():
            name = re.search(rf"^EMAIL_{n}_NAME=(.*)$", text, re.M)
            found.append((str(n), (name.group(1).strip() if name else "") or f"account {n}", addr.group(1).strip()))
    return found


def save(text: str, n: str, password: str) -> str:
    line = f"EMAIL_{n}_APP_PASSWORD={password}"
    pattern = rf"^EMAIL_{n}_APP_PASSWORD=.*$"
    if re.search(pattern, text, re.M):
        return re.sub(pattern, lambda _: line, text, count=1, flags=re.M)
    return re.sub(rf"^(EMAIL_{n}_ADDRESS=.*)$", lambda m: m.group(1) + "\n" + line, text, count=1, flags=re.M)


def save_groq(text: str, key: str) -> str:
    line = f"GROQ_API_KEY={key}"
    if re.search(r"^GROQ_API_KEY=.*$", text, re.M):
        return re.sub(r"^GROQ_API_KEY=.*$", lambda _: line, text, count=1, flags=re.M)
    return line + "\n" + text


def groq_ok(key: str) -> str:
    try:
        import groq
        groq.Groq(api_key=key, timeout=20).models.list()
        return "OK"
    except Exception as e:
        status = getattr(e, "status_code", None)
        if status == 401:
            return "Groq rejected this key. Copy it again from console.groq.com/keys."
        return "Couldn't reach Groq. Check your internet connection."


def login_ok(address: str, password: str) -> str:
    try:
        conn = imaplib.IMAP4_SSL("imap.gmail.com", timeout=20)
        conn.login(address, password)
        conn.logout()
        return "OK"
    except imaplib.IMAP4.error:
        return "Gmail refused it. Make sure you created it while signed in to this account."
    except OSError:
        return "Couldn't reach Gmail. Check your internet connection."


def main() -> None:
    text = ENV.read_text(encoding="utf-8-sig")
    accounts = accounts_in_env(text)
    if not accounts:
        raise SystemExit("No EMAIL_1_ADDRESS found in .env.")
    for n, name, address in accounts:
        print(f"\n[{n}] {name}: {address}")
        while True:
            password = getpass.getpass("    Paste its 16-letter app password (hidden; Enter to skip): ")
            password = password.replace(" ", "").strip()
            if not password:
                print("    Skipped.")
                break
            if not (len(password) == 16 and password.isalpha()):
                print(f"    That's {len(password)} characters{'' if password.isalpha() else ' with non-letters'}; "
                      "an app password is exactly 16 letters. Try again.")
                continue
            result = login_ok(address, password)
            if result != "OK":
                print("    " + result)
                if input("    Save it anyway? (y/N): ").strip().lower() != "y":
                    continue
            text = save(text, n, password)
            ENV.write_text(text, encoding="utf-8")
            print("    Saved to .env." + (" Login works." if result == "OK" else ""))
            break
    print("\nDone. Restart the assistant (start_assistant.bat) to use the new passwords.")


def gui() -> None:
    import threading
    import tkinter as tk

    BG, FIELD, FG, MUTED, ACCENT, GREEN, RED = "#1c1c1e", "#2c2c2e", "#f2f2f7", "#8e8e93", "#0a84ff", "#30d158", "#ff453a"
    text = {"value": ENV.read_text(encoding="utf-8-sig")}
    accounts = accounts_in_env(text["value"])
    root = tk.Tk()
    root.title("Gmail app passwords")
    root.configure(bg=BG, padx=24, pady=20)
    root.attributes("-topmost", True)
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    tk.Label(root, text="Paste your keys and passwords", bg=BG, fg=FG,
             font=("Segoe UI", 14, "bold"), anchor="w").pack(fill="x")
    tk.Label(root, text="Click a box, press Ctrl+V (or right-click > Paste). Leave a box empty to skip it.",
             bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w").pack(fill="x", pady=(2, 14))

    rows = []
    gframe = tk.Frame(root, bg=BG)
    gframe.pack(fill="x", pady=6)
    tk.Label(gframe, text="Groq API key  (from console.groq.com/keys, starts with gsk_)", bg=BG, fg=FG,
             font=("Segoe UI", 11), anchor="w").pack(fill="x")
    groq_entry = tk.Entry(gframe, show="\u2022", bg=FIELD, fg=FG, insertbackground=FG, relief="flat",
                          font=("Consolas", 14), width=30)
    groq_entry.pack(fill="x", ipady=6, pady=(4, 2))
    groq_status = tk.Label(gframe, text="", bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w")
    groq_status.pack(fill="x")
    groq_menu = tk.Menu(root, tearoff=0)
    groq_menu.add_command(label="Paste", command=lambda: groq_entry.event_generate("<<Paste>>"))
    groq_entry.bind("<Button-3>", lambda ev: groq_menu.tk_popup(ev.x_root, ev.y_root))
    tk.Label(root, text="Gmail app passwords (16 letters each)", bg=BG, fg=MUTED,
             font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x", pady=(10, 0))
    for n, name, address in accounts:
        frame = tk.Frame(root, bg=BG)
        frame.pack(fill="x", pady=6)
        tk.Label(frame, text=f"{name}  ({address})", bg=BG, fg=FG, font=("Segoe UI", 11), anchor="w").pack(fill="x")
        entry = tk.Entry(frame, show="\u2022", bg=FIELD, fg=FG, insertbackground=FG, relief="flat",
                         font=("Consolas", 14), width=30)
        entry.pack(fill="x", ipady=6, pady=(4, 2))
        status = tk.Label(frame, text="", bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w")
        status.pack(fill="x")
        count = tk.Label(frame, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="e")
        count.place(relx=1.0, y=0, anchor="ne")

        def update_count(_e=None, entry=entry, count=count):
            n_letters = len(entry.get().replace(" ", "").strip())
            count.configure(text=f"{n_letters}/16 letters" if n_letters else "",
                            fg=GREEN if n_letters == 16 else MUTED)
        entry.bind("<KeyRelease>", update_count)
        entry.bind("<<Paste>>", lambda e, f=update_count: root.after(10, f))

        menu = tk.Menu(root, tearoff=0)
        menu.add_command(label="Paste", command=lambda e=entry, f=update_count: (e.event_generate("<<Paste>>"), root.after(10, f)))
        entry.bind("<Button-3>", lambda ev, m=menu: m.tk_popup(ev.x_root, ev.y_root))
        rows.append((n, address, entry, status))

    button = tk.Button(root, text="Save and test", bg=ACCENT, fg="white", activebackground="#409cff",
                       activeforeground="white", relief="flat", font=("Segoe UI", 11, "bold"), padx=16, pady=6)
    button.pack(anchor="e", pady=(16, 0))

    def work(jobs):
        for n, address, password, status in jobs:
            if n == "groq":
                result = groq_ok(password)
                if result == "OK":
                    text["value"] = save_groq(text["value"], password)
                    ENV.write_text(text["value"], encoding="utf-8")
                    root.after(0, lambda s=status: s.configure(text="Saved to .env. Groq accepts it.", fg=GREEN))
                else:
                    root.after(0, lambda s=status, r=result: s.configure(text=r + " Not saved.", fg=RED))
                continue
            result = login_ok(address, password)
            if result == "OK":
                text["value"] = save(text["value"], n, password)
                ENV.write_text(text["value"], encoding="utf-8")
                root.after(0, lambda s=status: s.configure(text="Saved to .env. Login works.", fg=GREEN))
            else:
                root.after(0, lambda s=status, r=result: s.configure(text=r + " Not saved.", fg=RED))
        root.after(0, lambda: button.configure(state="normal", text="Save and test"))

    def on_click():
        jobs = []
        key = groq_entry.get().strip()
        if key:
            if not (key.startswith("gsk_") and len(key) > 30 and " " not in key):
                groq_status.configure(text="That doesn't look like a Groq key (they start with gsk_).", fg=RED)
            else:
                groq_status.configure(text="Testing the key...", fg=MUTED)
                jobs.append(("groq", "", key, groq_status))
        for n, address, entry, status in rows:
            password = entry.get().replace(" ", "").strip()
            if not password:
                continue
            if not (len(password) == 16 and password.isalpha()):
                status.configure(text=f"That's {len(password)} characters"
                                 f"{'' if password.isalpha() else ' with non-letters'}; an app password is "
                                 "exactly 16 letters.", fg=RED)
                continue
            status.configure(text="Testing the login...", fg=MUTED)
            jobs.append((n, address, password, status))
        if jobs:
            button.configure(state="disabled", text="Testing...")
            threading.Thread(target=work, args=(jobs,), daemon=True).start()

    button.configure(command=on_click)
    groq_entry.focus_set()
    root.mainloop()


if __name__ == "__main__":
    import sys
    main() if "--terminal" in sys.argv else gui()
