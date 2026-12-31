"""Desktop Assistant HUD window and Windows System Tray UI for PinkMen."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import scrolledtext
from typing import Callable

import pystray
from PIL import Image, ImageDraw


BG_DARK = "#080D16"
SURFACE = "#111A2B"
SURFACE_ALT = "#1A263D"
CYAN = "#00D4FF"
GREEN = "#2EE59D"
AMBER = "#FFB020"
RED = "#FF5C7A"
TEXT_PRIMARY = "#F0F6FC"
TEXT_MUTED = "#8FA3BF"


def _create_tray_image() -> Image.Image:
    """Draw a crisp PinkMen arc-reactor icon for the Windows system tray."""
    size = 64
    img = Image.new("RGBA", (size, size), (8, 13, 22, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), outline=(0, 212, 255, 255), width=5)
    draw.ellipse((16, 16, 48, 48), outline=(46, 229, 157, 255), width=3)
    draw.ellipse((25, 25, 39, 39), fill=(0, 212, 255, 255))
    return img


class JarvisDesktopApp:
    """Floating Desktop Assistant window + Windows System Tray controller."""

    def __init__(
        self,
        on_command: Callable[[str], None],
        on_toggle_mic: Callable[[], bool],
        on_cycle_language: Callable[[], str],
        on_set_language: Callable[[str], None],
        on_quit: Callable[[], None],
        initial_language: str = "auto",
    ) -> None:
        self.on_command = on_command
        self.on_toggle_mic = on_toggle_mic
        self.on_cycle_language = on_cycle_language
        self.on_set_language = on_set_language
        self.on_quit = on_quit
        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._always_on_top = True
        self._tray_icon: pystray.Icon | None = None
        self._is_closing = False
        self._command_history: list[str] = []
        self._history_index = 0

        self.root = tk.Tk()
        self.root.title("PinkMen Desktop Assistant")
        self.root.configure(bg=BG_DARK)
        self.root.attributes("-topmost", True)
        self.root.resizable(True, True)
        self.root.minsize(380, 460)

        width, height = 420, 560
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        pos_x = max(20, screen_w - width - 24)
        pos_y = max(20, screen_h - height - 72)
        self.root.geometry(f"{width}x{height}+{pos_x}+{pos_y}")

        # Closing window hides to System Tray instead of killing PinkMen.
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)

        self._build_ui(initial_language)
        self._start_tray()
        self.root.after(80, self._poll_events)

    def _build_ui(self, initial_language: str) -> None:
        # Top Header
        header = tk.Frame(self.root, bg=BG_DARK, padx=14, pady=10)
        header.pack(fill=tk.X)

        title_col = tk.Frame(header, bg=BG_DARK)
        title_col.pack(side=tk.LEFT, fill=tk.X, expand=True)

        title_row = tk.Frame(title_col, bg=BG_DARK)
        title_row.pack(anchor="w")

        self.status_dot = tk.Label(
            title_row, text="●", bg=BG_DARK, fg=CYAN, font=("Segoe UI", 13, "bold")
        )
        self.status_dot.pack(side=tk.LEFT, padx=(0, 6))

        tk.Label(
            title_row,
            text="PINKMEN",
            bg=BG_DARK,
            fg=CYAN,
            font=("Segoe UI", 14, "bold"),
        ).pack(side=tk.LEFT)

        self.net_badge = tk.Label(
            title_row,
            text="ONLINE",
            bg=SURFACE_ALT,
            fg=GREEN,
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=2,
        )
        self.net_badge.pack(side=tk.LEFT, padx=(10, 0))

        self.status_label = tk.Label(
            title_col,
            text="Initializing...",
            bg=BG_DARK,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        )
        self.status_label.pack(anchor="w", pady=(2, 0))

        # Top Right Controls
        btn_row = tk.Frame(header, bg=BG_DARK)
        btn_row.pack(side=tk.RIGHT)

        self.lang_btn = tk.Button(
            btn_row,
            text=self._format_lang_label(initial_language),
            command=self._handle_cycle_language,
            bg=SURFACE_ALT,
            fg=CYAN,
            activebackground=SURFACE,
            activeforeground=CYAN,
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=4,
            cursor="hand2",
        )
        self.lang_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.pin_btn = tk.Button(
            btn_row,
            text="Pin",
            command=self._toggle_pin,
            bg=SURFACE_ALT,
            fg=GREEN,
            activebackground=SURFACE,
            activeforeground=GREEN,
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=4,
            cursor="hand2",
        )
        self.pin_btn.pack(side=tk.LEFT, padx=(0, 6))

        tk.Button(
            btn_row,
            text="Hide",
            command=self.hide_window,
            bg=SURFACE_ALT,
            fg=TEXT_MUTED,
            activebackground=SURFACE,
            activeforeground=TEXT_PRIMARY,
            relief=tk.FLAT,
            font=("Segoe UI", 9),
            padx=8,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        # Quick Actions Bar
        quick_bar = tk.Frame(self.root, bg=BG_DARK, padx=14, pady=4)
        quick_bar.pack(fill=tk.X)

        quick_commands = [
            ("New Tab", "open new chrome tab"),
            ("Status", "system status"),
            ("Screenshot", "take screenshot"),
            ("Hindi/EN", None),
        ]
        for label, cmd in quick_commands:
            action = (
                self._handle_cycle_language
                if cmd is None
                else (lambda c=cmd: self._submit_command(c))
            )
            tk.Button(
                quick_bar,
                text=label,
                command=action,
                bg=SURFACE,
                fg=TEXT_PRIMARY,
                activebackground=SURFACE_ALT,
                activeforeground=CYAN,
                relief=tk.FLAT,
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=4,
                cursor="hand2",
            ).pack(side=tk.LEFT, padx=(0, 6))

        # Conversation Log
        log_frame = tk.Frame(self.root, bg=SURFACE, padx=2, pady=2)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=14, pady=(8, 8))

        self.log_box = scrolledtext.ScrolledText(
            log_frame,
            wrap=tk.WORD,
            bg=SURFACE,
            fg=TEXT_PRIMARY,
            insertbackground=CYAN,
            relief=tk.FLAT,
            font=("Segoe UI", 10),
            padx=10,
            pady=10,
            state=tk.DISABLED,
        )
        self.log_box.pack(fill=tk.BOTH, expand=True)
        self.log_box.tag_config("user", foreground=GREEN, font=("Segoe UI", 10, "bold"))
        self.log_box.tag_config("jarvis", foreground=CYAN, font=("Segoe UI", 10, "bold"))
        self.log_box.tag_config("sys", foreground=TEXT_MUTED, font=("Segoe UI", 9, "italic"))

        # Bottom Controls (Input + Send + Mic)
        bottom = tk.Frame(self.root, bg=BG_DARK, padx=14, pady=10)
        bottom.pack(fill=tk.X)

        self.cmd_entry = tk.Entry(
            bottom,
            bg=SURFACE_ALT,
            fg=TEXT_PRIMARY,
            insertbackground=CYAN,
            relief=tk.FLAT,
            font=("Segoe UI", 10),
        )
        self.cmd_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=8, padx=(0, 8))
        self.cmd_entry.insert(0, "Ask PinkMen or type a command...")
        self.cmd_entry.configure(fg=TEXT_MUTED)
        self.cmd_entry.bind("<FocusIn>", self._clear_entry_placeholder)
        self.cmd_entry.bind("<FocusOut>", self._restore_entry_placeholder)
        self.cmd_entry.bind("<Return>", lambda _e: self._submit_entry())
        self.cmd_entry.bind("<Up>", lambda _e: self._history_previous())
        self.cmd_entry.bind("<Down>", lambda _e: self._history_next())
        self.root.bind("<Control-l>", lambda _e: self._focus_command_entry())
        self.root.bind("<Escape>", lambda _e: self.hide_window())

        tk.Button(
            bottom,
            text="Send",
            command=self._submit_entry,
            bg=GREEN,
            fg=BG_DARK,
            activebackground="#25C989",
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=7,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 6))

        self.mic_btn = tk.Button(
            bottom,
            text="Mic ON",
            command=self._handle_toggle_mic,
            bg=CYAN,
            fg=BG_DARK,
            activebackground="#00B8DE",
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=7,
            cursor="hand2",
        )
        self.mic_btn.pack(side=tk.LEFT)

    @staticmethod
    def _format_lang_label(lang: str) -> str:
        return {"en": "EN", "hi": "HI (हिन्दी)", "auto": "AUTO (EN+HI)"}.get(lang, "AUTO")

    def _start_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Show / Hide PinkMen", lambda _i, _m: self.post_toggle_window(), default=True),
            pystray.MenuItem(
                "Language",
                pystray.Menu(
                    pystray.MenuItem("Auto (English + Hindi)", lambda _i, _m: self._tray_set_lang("auto")),
                    pystray.MenuItem("English", lambda _i, _m: self._tray_set_lang("en")),
                    pystray.MenuItem("Hindi (हिन्दी)", lambda _i, _m: self._tray_set_lang("hi")),
                ),
            ),
            pystray.MenuItem("Pause / Resume Mic", lambda _i, _m: self._events.put(("toggle_mic", None))),
            pystray.MenuItem("Quit PinkMen", lambda _i, _m: self._events.put(("quit", None))),
        )
        self._tray_icon = pystray.Icon("PINKMEN", _create_tray_image(), "PinkMen Desktop Assistant (Jarvis compatible)", menu)
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def _tray_set_lang(self, lang: str) -> None:
        self._events.put(("set_lang", lang))

    def _toggle_pin(self) -> None:
        self._always_on_top = not self._always_on_top
        self.root.attributes("-topmost", self._always_on_top)
        self.pin_btn.configure(fg=GREEN if self._always_on_top else TEXT_MUTED)

    def _handle_cycle_language(self) -> None:
        new_lang = self.on_cycle_language()
        self.set_language_badge(new_lang)

    def _handle_toggle_mic(self) -> None:
        paused = self.on_toggle_mic()
        self.set_mic_paused(paused)

    def _clear_entry_placeholder(self, _event=None) -> None:
        if self.cmd_entry.get() == "Ask PinkMen or type a command...":
            self.cmd_entry.delete(0, tk.END)
            self.cmd_entry.configure(fg=TEXT_PRIMARY)

    def _restore_entry_placeholder(self, _event=None) -> None:
        if not self.cmd_entry.get().strip():
            self.cmd_entry.insert(0, "Ask PinkMen or type a command...")
            self.cmd_entry.configure(fg=TEXT_MUTED)

    def _focus_command_entry(self) -> None:
        self.cmd_entry.focus_set()
        self._clear_entry_placeholder()

    def _history_previous(self) -> None:
        if not self._command_history:
            return
        self._history_index = max(0, self._history_index - 1)
        self._clear_entry_placeholder()
        self.cmd_entry.delete(0, tk.END)
        self.cmd_entry.insert(0, self._command_history[self._history_index])

    def _history_next(self) -> None:
        if not self._command_history:
            return
        self._history_index = min(len(self._command_history), self._history_index + 1)
        self._clear_entry_placeholder()
        self.cmd_entry.delete(0, tk.END)
        if self._history_index < len(self._command_history):
            self.cmd_entry.insert(0, self._command_history[self._history_index])

    def _submit_entry(self) -> None:
        text = self.cmd_entry.get().strip()
        if not text or text == "Ask PinkMen or type a command...":
            return
        self._command_history.append(text)
        self._history_index = len(self._command_history)
        self.cmd_entry.delete(0, tk.END)
        self._restore_entry_placeholder()
        self._submit_command(text)

    def _submit_command(self, text: str) -> None:
        threading.Thread(target=self.on_command, args=(text,), daemon=True).start()

    # Thread-safe UI update methods
    def post_log(self, speaker: str, message: str) -> None:
        self._events.put(("log", (speaker, message)))

    def post_status(self, status: str, color: str = CYAN) -> None:
        self._events.put(("status", (status, color)))

    def post_network(self, online: bool) -> None:
        self._events.put(("network", online))

    def post_language(self, lang: str) -> None:
        self._events.put(("language", lang))

    def post_toggle_window(self) -> None:
        self._events.put(("toggle_window", None))

    def post_quit(self) -> None:
        self._events.put(("quit", None))

    def set_language_badge(self, lang: str) -> None:
        self.lang_btn.configure(text=self._format_lang_label(lang))

    def set_mic_paused(self, paused: bool) -> None:
        if paused:
            self.mic_btn.configure(text="Mic OFF", bg=SURFACE_ALT, fg=AMBER)
        else:
            self.mic_btn.configure(text="Mic ON", bg=CYAN, fg=BG_DARK)

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self._focus_command_entry()

    def hide_window(self) -> None:
        self.root.withdraw()

    def _poll_events(self) -> None:
        if self._is_closing:
            return
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == "log":
                    speaker, message = payload  # type: ignore[misc]
                    self._append_log(str(speaker), str(message))
                elif kind == "status":
                    status, color = payload  # type: ignore[misc]
                    self.status_label.configure(text=str(status))
                    self.status_dot.configure(fg=str(color))
                elif kind == "network":
                    online = bool(payload)
                    self.net_badge.configure(
                        text="ONLINE" if online else "OFFLINE",
                        fg=GREEN if online else AMBER,
                    )
                elif kind == "language":
                    self.set_language_badge(str(payload))
                elif kind == "toggle_window":
                    if self.root.state() == "withdrawn":
                        self.show_window()
                    else:
                        self.hide_window()
                elif kind == "toggle_mic":
                    self._handle_toggle_mic()
                elif kind == "set_lang":
                    lang = str(payload)
                    self.on_set_language(lang)
                    self.set_language_badge(lang)
                elif kind == "quit":
                    self._shutdown()
                    return
        except queue.Empty:
            pass
        self.root.after(80, self._poll_events)

    def _append_log(self, speaker: str, message: str) -> None:
        tag = "sys"
        if speaker == "YOU":
            tag = "user"
        elif speaker in {"JARVIS", "PINKMEN"}:
            tag = "jarvis"

        self.log_box.configure(state=tk.NORMAL)
        if self.log_box.index("end-1c") != "1.0":
            self.log_box.insert(tk.END, "\n\n")
        self.log_box.insert(tk.END, f"{speaker}: ", tag)
        self.log_box.insert(tk.END, message)
        if int(self.log_box.index("end-1c").split(".")[0]) > 300:
            self.log_box.delete("1.0", "101.0")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _shutdown(self) -> None:
        self._is_closing = True
        try:
            if self._tray_icon is not None:
                self._tray_icon.stop()
        except Exception:
            pass
        self.on_quit()
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()
