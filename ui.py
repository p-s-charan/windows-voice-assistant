"""Futuristic command window: an animated core (hud.Reactor), a search bar and a microphone button.

All Tk calls happen on the main thread. Other threads talk to the window through post(),
which queues a call that the Tk loop runs on its next tick.
"""
import ctypes
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox
from typing import Callable

import hud
import mic_switch

# Colours (dark sci-fi theme: deep navy, neon cyan)
BORDER = "#0f4c5c"
BG = "#05070d"
FIELD = "#0b1622"
FG = "#e6fbff"
MUTED = "#5f8a99"
ACCENT = "#00b8d4"
RED = "#ff3d57"
GREEN = "#1de9b6"
GLOW = {"idle": "#0f4c5c", "listening": "#00e5ff", "thinking": "#7c4dff", "done": "#00b8d4", "error": "#ff3d57"}

WIDTH = 680
SEND_TIMEOUT = 180  # seconds before an unanswered send confirmation counts as "don't send"
FONT = "Segoe UI"

try:  # crisp text on high-DPI screens
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except (AttributeError, OSError):
    pass


class CommandWindow:
    def __init__(self, name: str, on_submit: Callable[[str], None], on_mic: Callable[[], None]):
        self.on_submit = on_submit
        self.on_mic = on_mic
        self.busy = False
        self.modal = False
        self._calls: queue.Queue = queue.Queue()
        self._pulse_on = False
        self._shown_at = 0.0
        self._by_voice = False  # opened by the wake word: Windows won't give us focus, so don't auto-hide

        root = self.root = tk.Tk()
        root.withdraw()
        root.title(name)
        root.overrideredirect(True)  # no title bar
        root.attributes("-topmost", True)
        root.configure(bg=BORDER)
        # Fonts scale with Windows display scaling; scale our pixel sizes to match.
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self.width = int(WIDTH * self.scale)

        frame = tk.Frame(root, bg=BG, padx=16, pady=14)
        frame.pack(fill="both", expand=True, padx=2, pady=2)  # 2px glowing border

        # --- animated core ------------------------------------------------------
        self.reactor = hud.Reactor(frame, self.width - int(36 * self.scale), int(218 * self.scale), self.scale)
        self.reactor.canvas.pack(fill="x", pady=(0, 12))

        # --- search row -------------------------------------------------------
        row = tk.Frame(frame, bg=FIELD, padx=14, pady=10, highlightthickness=1,
                       highlightbackground="#123a48", highlightcolor="#123a48")
        row.pack(fill="x")

        tk.Label(row, text="›", bg=FIELD, fg=ACCENT, font=("Bahnschrift", 20)).pack(side="left", padx=(0, 10))

        self.entry = tk.Entry(
            row, bg=FIELD, fg=FG, insertbackground=FG, relief="flat", bd=0,
            font=("Bahnschrift", 16), highlightthickness=0, selectbackground=ACCENT,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=4)

        # Placeholder: a label laid over the entry, hidden once there is text.
        self.placeholder = tk.Label(row, text=f"Ask {name} anything...", bg=FIELD, fg=MUTED,
                                    font=("Bahnschrift Light", 16), cursor="xterm")
        self.placeholder.place(in_=self.entry, x=2, rely=0.5, anchor="w")
        self.placeholder.bind("<Button-1>", lambda e: self.entry.focus_set())

        size = int(40 * self.scale)
        self.mic = tk.Canvas(row, width=size, height=size, bg=FIELD, highlightthickness=0, cursor="hand2")
        self.mic.pack(side="right", padx=(10, 0))
        self._draw_mic(MUTED, FIELD)
        self.mic.bind("<Button-1>", lambda e: self._mic_clicked())
        self.mic.bind("<Button-3>", lambda e: mic_switch.toggle())  # right-click: microphone on/off
        mic_switch.watch(lambda on: self.post(self._mic_switched, on))
        self.mic.bind("<Enter>", lambda e: self._mic_hover(True))
        self.mic.bind("<Leave>", lambda e: self._mic_hover(False))

        # --- status + reply ---------------------------------------------------
        self.status = tk.Label(frame, text="Enter to send  ·  mic to speak  ·  Esc to close",
                               bg=BG, fg=MUTED, font=("Bahnschrift", 10), anchor="w", justify="left",
                               wraplength=self.width - int(60 * self.scale))  # long mic hints wrap
        self.status.pack(fill="x", pady=(12, 0))

        self.reply = tk.Label(frame, text="", bg=BG, fg=FG, font=(FONT, 12), anchor="w",
                              padx=10, pady=8, highlightthickness=1, highlightbackground="#123a48",
                              justify="left", wraplength=self.width - int(60 * self.scale))
        # packed only when there is a reply

        # --- key bindings -----------------------------------------------------
        self.entry.bind("<Return>", lambda e: self._submit())
        self.entry.bind("<KeyRelease>", lambda e: self._update_placeholder())
        root.bind("<Escape>", lambda e: self.hide())
        root.bind("<FocusOut>", lambda e: root.after(150, self._hide_if_unfocused))
        root.bind("<FocusIn>", lambda e: setattr(self, "_by_voice", False))  # you clicked in: normal rules again

        root.after(30, self._pump)
        root.after(50, self._round_corners)

    # ---------------------------------------------------------------- threading
    def post(self, fn: Callable, *args) -> None:
        """Run fn(*args) on the Tk thread. Safe to call from any thread."""
        self._calls.put((fn, args))

    def _pump(self) -> None:
        # Schedule the next pump first: a call that waits (like the send-email dialog) runs a nested
        # event loop, and the queue must keep moving while it's open.
        self.root.after(30, self._pump)
        while True:
            try:
                fn, args = self._calls.get_nowait()
            except queue.Empty:
                return
            try:
                fn(*args)
            except Exception as e:  # one bad UI update shouldn't stop all later ones
                print(f"[ui] {e!r}")

    def _round_corners(self) -> None:
        """Windows 11 rounded corners (ignored on older Windows)."""
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        except (AttributeError, OSError):
            pass

    # ------------------------------------------------- live animation inputs
    def feed_level(self, rms: float) -> None:
        """Microphone loudness while recording; safe to call from the audio thread."""
        self.reactor.feed_level(rms)

    def set_speaking(self, speaking: bool) -> None:
        self.reactor.speaking = speaking

    def run(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        self.root.destroy()

    # --------------------------------------------------------------- visibility
    @property
    def visible(self) -> bool:
        return self.root.state() != "withdrawn"

    def toggle(self) -> None:
        self.hide() if self.visible else self.show()

    def show(self) -> None:
        if not self.busy:
            self.entry.delete(0, "end")
            self._set_reply("")
            self.set_state("idle")
        self._update_placeholder()
        root = self.root
        root.update_idletasks()
        height = root.winfo_reqheight()
        x = (root.winfo_screenwidth() - self.width) // 2
        y = root.winfo_screenheight() // 4
        root.geometry(f"{self.width}x{height}+{x}+{y}")
        root.deiconify()
        root.lift()
        self.reactor.start()
        self._shown_at = time.monotonic()
        self._force_focus()
        self.entry.focus_set()
        root.after(120, self._force_focus)  # second try: Windows sometimes ignores the first

    def show_by_voice(self) -> None:
        """Open for the wake word, in the listening state. Shown on top even if Windows refuses focus."""
        self.busy = False
        self.show()
        self.busy = True
        self._by_voice = True
        self.set_state("listening")

    def hide(self) -> None:
        if not self.modal:
            self._by_voice = False
            self.root.withdraw()
            self.reactor.stop()  # no animation work while hidden

    def _hide_if_unfocused(self) -> None:
        if time.monotonic() - self._shown_at < 1.0:
            return  # don't vanish while Windows is still handing us focus
        if self._by_voice and self.root.focus_get() is None:
            return  # voice-opened windows never had focus; they close via _voice_idle_hide
        if self.visible and not self.busy and not self.modal and self.root.focus_get() is None:
            self.hide()

    VOICE_IDLE_SECONDS = 15

    def _voice_idle_hide(self, shown_at: float) -> None:
        """After a voice command, close the window if nobody touched it (and it wasn't reopened)."""
        if (self._by_voice and self.visible and not self.busy and not self.modal
                and self._shown_at == shown_at and self.root.focus_get() is None):
            self.hide()

    def _force_focus(self) -> None:
        """Windows blocks background apps from stealing focus; a synthetic Alt tap lifts that."""
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            # Only when another program is in front: an Alt tap on our own window puts it in
            # Windows "menu mode", which freezes Tk's timers until the next key press.
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
            if pid.value != os.getpid():
                user32.keybd_event(0x12, 0, 0, 0)  # Alt down
                user32.keybd_event(0x12, 0, 2, 0)  # Alt up
                user32.SetForegroundWindow(hwnd)
        except (AttributeError, OSError):
            pass
        self.root.focus_force()
        self.entry.focus_set()

    def _resize(self) -> None:
        self.root.update_idletasks()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        self.root.geometry(f"{self.width}x{self.root.winfo_reqheight()}+{x}+{y}")

    # ------------------------------------------------------------------ actions
    def _submit(self) -> None:
        text = self.entry.get().strip()
        if not text or self.busy:
            return
        self.busy = True
        self.set_state("thinking")
        self.on_submit(text)

    def _mic_clicked(self) -> None:
        if self.busy:
            return
        if not mic_switch.is_on():
            self.status.config(text="Microphone is OFF  ·  right-click the mic or press Ctrl+Alt+Shift+M to turn it on"
                                    "  ·  typing still works", fg=RED)
            return
        self.busy = True
        self.set_state("listening")
        self.on_mic()

    def _update_placeholder(self) -> None:
        if self.entry.get():
            self.placeholder.place_forget()
        else:
            self.placeholder.place(in_=self.entry, x=2, rely=0.5, anchor="w")

    # -------------------------------------------- state updates (Tk thread only)
    def set_text(self, text: str) -> None:
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self._update_placeholder()

    def set_state(self, state: str, message: str = "") -> None:
        """state: idle | listening | thinking | done | error"""
        styles = {
            "idle": (MUTED, "Enter to send  ·  mic to speak  ·  Esc to close"),
            "listening": ("#00e5ff", "Listening... speak now"),
            "thinking": (ACCENT, "Working on it..."),
            "done": (GREEN, "Done  ·  type or speak another command"),
            "error": (RED, "Something went wrong"),
        }
        colour, default = styles[state]
        self.reactor.set_mode(state)
        self.root.configure(bg=GLOW.get(state, BORDER))  # the border glows with the mood
        self.status.config(text=message or default, fg=colour if state != "idle" else MUTED)
        if state in ("idle", "done", "error"):
            self.busy = False
        if state in ("done", "error") and self._by_voice:
            shown_at = self._shown_at
            self.root.after(self.VOICE_IDLE_SECONDS * 1000, lambda: self._voice_idle_hide(shown_at))
        if state in ("done", "error"):  # command finished: empty the bar for the next one
            self.entry.delete(0, "end")
            self._update_placeholder()
            self.entry.focus_set()
        if state == "idle" and not message and not mic_switch.is_on():
            self.status.config(text="Microphone OFF  ·  Enter to send  ·  Ctrl+Alt+Shift+M turns the mic on")
        self._pulse_on = state == "listening"
        if self._pulse_on:
            self._pulse(True)
        else:
            self._draw_mic(MUTED, FIELD)

    def _mic_switched(self, on: bool) -> None:
        if not self.busy:
            self.status.config(text="Microphone ON  ·  say the name or click the mic" if on else
                               "Microphone OFF  ·  Jarvis won't listen  ·  Ctrl+Alt+Shift+M turns it back on",
                               fg=GREEN if on else RED)
        if not self._pulse_on:
            self._draw_mic(MUTED, FIELD)

    def show_reply(self, text: str) -> None:
        self._set_reply(text)

    def _set_reply(self, text: str) -> None:
        self.reply.config(text=text)
        if text:
            self.reply.pack(fill="x", pady=(10, 0))
        else:
            self.reply.pack_forget()
        if self.visible:
            self._resize()

    def confirm(self, title: str, message: str) -> bool:
        """Ask yes/no. Callable from a worker thread: blocks until the user answers."""
        if threading.current_thread() is threading.main_thread():
            return self._ask(title, message)
        done = threading.Event()
        result = {}

        def ask():
            result["ok"] = self._ask(title, message)
            done.set()

        self.post(ask)
        done.wait()
        return result["ok"]

    def _ask(self, title: str, message: str) -> bool:
        self.modal = True
        try:
            if not self.visible:
                self.show()
            return messagebox.askyesno(title, message, parent=self.root)
        finally:
            self.modal = False
            self.entry.focus_set()

    # ------------------------------------------------------- email confirmation
    def confirm_send(self, sender: str, to: str, cc: str, subject: str, body: str, warning: str = "") -> dict:
        """Show the email, let the user edit it, and wait for a button.

        Callable from any thread. Returns {"action": "send" | "draft" | "cancel", "to", "cc", "subject",
        "body"} with the final (possibly edited) text. "send" ONLY comes from a click on Send email;
        Esc, closing the window, or SEND_TIMEOUT seconds without activity all give "cancel".
        """
        cancelled = {"action": "cancel", "to": to, "cc": cc, "subject": subject, "body": body}
        if threading.current_thread() is threading.main_thread():
            result = dict(cancelled)
            dlg = self._open_send_dialog(sender, to, cc, subject, body, result.update, warning)
            self.root.wait_window(dlg)
            return result
        done = threading.Event()
        result = dict(cancelled)

        def answered(decision: dict) -> None:
            result.update(decision)
            done.set()

        def open_dialog() -> None:
            try:
                self._open_send_dialog(sender, to, cc, subject, body, answered, warning)
            except Exception:
                answered(cancelled)  # couldn't show it: never send unseen
                raise

        self.post(open_dialog)
        done.wait()
        return result

    def _open_send_dialog(self, sender: str, to: str, cc: str, subject: str, body: str,
                          on_answer: Callable[[dict], None], warning: str = "") -> tk.Toplevel:
        """Open the editable confirmation window (doesn't block)."""
        self.modal = True
        if not self.visible:
            self.show()
        state = {"done": False, "timer": None}
        dlg = tk.Toplevel(self.root, bg=BG, padx=22, pady=18)
        dlg.title("Send this email?")
        dlg.attributes("-topmost", True)
        dlg.resizable(False, False)

        tk.Label(dlg, text="Send this email?", bg=BG, fg=FG, font=(FONT, 15, "bold"), anchor="w").pack(fill="x")
        tk.Label(dlg, text="You can edit anything below. Nothing is sent unless you click Send email.",
                 bg=BG, fg=MUTED, font=(FONT, 10), anchor="w").pack(fill="x", pady=(2, 12))
        if warning:
            tk.Label(dlg, text=warning, bg=BG, fg="#ff9f0a", font=(FONT, 10, "bold"), anchor="w", justify="left",
                     wraplength=int(560 * self.scale)).pack(fill="x", pady=(0, 10))

        grid = tk.Frame(dlg, bg=BG)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        tk.Label(grid, text="From", bg=BG, fg=MUTED, font=(FONT, 11), anchor="w").grid(row=0, column=0, sticky="w", padx=(0, 14), pady=3)
        tk.Label(grid, text=sender, bg=BG, fg=FG, font=(FONT, 11), anchor="w").grid(row=0, column=1, sticky="w", pady=3)
        fields = {}
        for r, (key, label, value) in enumerate([("to", "To", to), ("cc", "Cc", cc), ("subject", "Subject", subject)], start=1):
            tk.Label(grid, text=label, bg=BG, fg=MUTED, font=(FONT, 11), anchor="w").grid(row=r, column=0, sticky="w", padx=(0, 14), pady=3)
            entry = tk.Entry(grid, bg=FIELD, fg=FG, insertbackground=FG, relief="flat", width=56,
                             font=(FONT, 11, "bold" if key == "to" else "normal"))
            entry.insert(0, value)
            entry.grid(row=r, column=1, sticky="ew", pady=3, ipady=4)
            fields[key] = entry

        box = tk.Frame(dlg, bg=FIELD, padx=12, pady=10)
        box.pack(fill="both", expand=True, pady=(12, 6))
        text = tk.Text(box, bg=FIELD, fg=FG, font=(FONT, 11), relief="flat", wrap="word", height=12,
                       width=58, highlightthickness=0, insertbackground=FG, undo=True)
        bar = tk.Scrollbar(box, command=text.yview)
        text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.insert("1.0", body)

        error = tk.Label(dlg, text="", bg=BG, fg=RED, font=(FONT, 10), anchor="w")
        error.pack(fill="x", pady=(0, 6))
        buttons = tk.Frame(dlg, bg=BG)
        buttons.pack(fill="x")

        def values() -> dict:
            return {"to": fields["to"].get().strip(), "cc": fields["cc"].get().strip(),
                    "subject": fields["subject"].get().strip(), "body": text.get("1.0", "end-1c")}

        def bad_addresses(v: dict) -> str:
            from email.utils import getaddresses
            if not v["to"]:
                return "Add at least one address in To."
            for field in (v["to"], v["cc"]):
                for part in filter(None, (p.strip() for p in field.split(","))):
                    name, addr = getaddresses([part])[0]
                    if not addr or "@" not in addr or " " in addr or "." not in addr.split("@")[-1]:
                        return f"'{part}' doesn't look like an email address."
            return ""

        def finish(action: str) -> None:
            if state["done"]:
                return
            v = values()
            if action in ("send", "draft"):
                problem = bad_addresses(v) if action == "send" else ""
                if problem:
                    error.configure(text=problem)
                    return
            state["done"] = True
            try:
                dlg.after_cancel(state["timer"])
            except Exception:
                pass
            dlg.grab_release()
            dlg.destroy()
            self.modal = False
            self.entry.focus_set()
            on_answer({"action": action, **v})

        def restart_timer(_event=None) -> None:  # editing keeps the window open
            if state["timer"] is not None:
                try:
                    dlg.after_cancel(state["timer"])
                except Exception:
                    pass
            state["timer"] = dlg.after(SEND_TIMEOUT * 1000, lambda: finish("cancel"))

        send_btn = tk.Button(buttons, text="Send email", command=lambda: finish("send"), bg=ACCENT, fg="white",
                             activebackground="#409cff", activeforeground="white", relief="flat",
                             font=(FONT, 11, "bold"), padx=16, pady=6, cursor="hand2")
        draft_btn = tk.Button(buttons, text="Save as draft", command=lambda: finish("draft"), bg=FIELD, fg=FG,
                              activebackground=BORDER, activeforeground=FG, relief="flat",
                              font=(FONT, 11), padx=16, pady=6, cursor="hand2")
        cancel_btn = tk.Button(buttons, text="Don't send", command=lambda: finish("cancel"), bg=FIELD, fg=FG,
                               activebackground=BORDER, activeforeground=FG, relief="flat",
                               font=(FONT, 11), padx=16, pady=6, cursor="hand2")
        send_btn.pack(side="right")
        draft_btn.pack(side="right", padx=(0, 10))
        cancel_btn.pack(side="left")
        # Only a mouse click can send: Send can't take keyboard focus, so Tab + Space can't press it.
        send_btn.configure(takefocus=0)
        for key in ("<space>", "<Return>", "<KP_Enter>"):
            send_btn.bind(key, lambda e: "break")

        # Keyboard can never send: Enter types a new line in the message, Esc cancels.
        dlg.bind("<Escape>", lambda e: finish("cancel"))
        dlg.bind("<Key>", restart_timer, add="+")
        dlg.protocol("WM_DELETE_WINDOW", lambda: finish("cancel"))
        restart_timer()

        dlg.update_idletasks()
        x = (dlg.winfo_screenwidth() - dlg.winfo_reqwidth()) // 2
        y = max(20, (dlg.winfo_screenheight() - dlg.winfo_reqheight()) // 3)
        dlg.geometry(f"+{x}+{y}")
        dlg.lift()
        dlg.grab_set()
        cancel_btn.focus_set()
        return dlg

    # --------------------------------------------------------------- mic icon
    def _draw_mic(self, icon: str, circle: str, radius: int = 18) -> None:
        c = self.mic
        c.delete("all")
        cx, cy = 20, 20
        c.create_oval(cx - radius, cy - radius, cx + radius, cy + radius, fill=circle, outline="")
        # capsule
        c.create_oval(cx - 4, cy - 11, cx + 4, cy - 3, fill=icon, outline="")
        c.create_rectangle(cx - 4, cy - 7, cx + 4, cy + 1, fill=icon, outline="")
        c.create_oval(cx - 4, cy - 3, cx + 4, cy + 5, fill=icon, outline="")
        # cradle, stem, base
        c.create_arc(cx - 8, cy - 7, cx + 8, cy + 8, start=180, extent=180, style="arc", outline=icon, width=2)
        c.create_line(cx, cy + 8, cx, cy + 12, fill=icon, width=2)
        c.create_line(cx - 5, cy + 12, cx + 5, cy + 12, fill=icon, width=2)
        if not mic_switch.is_on():  # microphone switched off: red slash across the icon
            c.create_line(cx - 11, cy - 11, cx + 11, cy + 11, fill=RED, width=3)
        c.scale("all", 0, 0, self.scale, self.scale)

    def _mic_hover(self, inside: bool) -> None:
        if not self._pulse_on:
            self._draw_mic("#00e5ff" if inside else MUTED, "#10283a" if inside else FIELD)

    def _pulse(self, big: bool) -> None:
        if not self._pulse_on:
            return
        self._draw_mic(BG, "#00e5ff", 19 if big else 16)
        self.root.after(450, self._pulse, not big)
