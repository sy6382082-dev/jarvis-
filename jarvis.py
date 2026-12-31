"""JARVIS - Production-ready Windows desktop voice assistant (Online + Offline Hybrid)."""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import edge_tts
import psutil
import pyautogui
import pygetwindow as gw
import pygame
import pyperclip
import pyttsx3
import speech_recognition as sr
import vosk
from dotenv import load_dotenv
from google import genai
from google.genai import types

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
LOG_PATH = BASE_DIR / "jarvis.log"
VOSK_EN_DIR = BASE_DIR / "models" / "vosk-model-small-en-us-0.15"
VOSK_HI_DIR = BASE_DIR / "models" / "vosk-model-small-hi-0.22"
NOTES_DIR = BASE_DIR / "notes"
SCREENSHOTS_DIR = BASE_DIR / "screenshots"

load_dotenv(dotenv_path=ENV_PATH)

WAKE_WORDS = ("jarvis", "जार्विस", "जरविस", "जर्विस", "जार्बिस")
EN_TTS_VOICE = "en-US-ChristopherNeural"
HI_TTS_VOICE = "hi-IN-MadhurNeural"
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
FALLBACK_GEMINI_MODEL = "gemini-3.5-flash-lite"

# Prevent FailSafeException if the cursor rests at screen corner (0, 0) during automation.
pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.05

SYSTEM_INSTRUCTION = (
    "You are JARVIS, a helpful, intelligent Windows desktop voice assistant with full local PC control. "
    "You fluently understand English, Hindi (Devanagari), and Hinglish (Hindi written in Latin script). "
    "Reply in the same language the user uses: reply in natural Hindi (Devanagari script) if the user "
    "speaks Hindi or Hinglish, and reply in English if the user speaks English. "
    "Your responses will be spoken aloud through text-to-speech. "
    "Keep every reply concise (1 to 3 short sentences) with plain conversational text only — NO markdown "
    "symbols, asterisks, bullet points, backticks, or emojis. "
    "Always execute the matching local PC control tool immediately instead of asking unnecessary follow-ups. "
    "Tool rules: "
    "Use browser_action for opening new tabs, closing/switching/refreshing tabs, incognito windows, or websites. "
    "Use window_action for closing, minimizing, maximizing, snapping, switching windows, showing desktop, or screenshots. "
    "If the user says 'close this' or 'ise band karo', call window_action('close_window'). "
    "Use focus_application or open_application to switch to or open apps like Chrome, WhatsApp, Notepad, VS Code, or Explorer. "
    "Use type_text (passing target_app when the user names an app like Notepad, WhatsApp, or Chrome) to type or send messages. "
    "Use set_language('hi'), set_language('en'), or set_language('auto') if the user asks to switch voice language."
)


def setup_logging() -> logging.Logger:
    """Configure rotating file logging (and console logging when stderr exists)."""
    logger = logging.getLogger("jarvis")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    file_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)

    return logger


logger = setup_logging()


def is_offline_forced() -> bool:
    """Return True if JARVIS_OFFLINE_ONLY is enabled in environment."""
    return os.getenv("JARVIS_OFFLINE_ONLY", "").strip().lower() in {"1", "true", "yes"}


_NETWORK_STATE_LOCK = threading.Lock()
_NETWORK_STATE: tuple[float, bool] | None = None
_NETWORK_CACHE_SECONDS = 5.0


def is_online(timeout: float = 1.0) -> bool:
    """Check internet access, with a short cache for repeated UI and voice checks."""
    global _NETWORK_STATE
    if is_offline_forced():
        return False

    now = time.monotonic()
    with _NETWORK_STATE_LOCK:
        if _NETWORK_STATE is not None:
            checked_at, result = _NETWORK_STATE
            if now - checked_at < _NETWORK_CACHE_SECONDS:
                return result

    try:
        with socket.create_connection(("generativelanguage.googleapis.com", 443), timeout=timeout):
            result = True
    except OSError:
        result = False

    with _NETWORK_STATE_LOCK:
        _NETWORK_STATE = (now, result)
    return result


# ---------------------------------------------------------------------------
# Local PC & Laptop Automation Tools
# ---------------------------------------------------------------------------

def _resolve_chrome_executable() -> str | None:
    """Locate Google Chrome executable on Windows if installed in standard paths."""
    candidates = [
        Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return shutil.which("chrome")


def _resolve_vscode_executable() -> str | None:
    """Locate Visual Studio Code executable on Windows."""
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Microsoft VS Code/Code.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft VS Code/Code.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft VS Code/Code.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return shutil.which("code")


def _launch_detached(cmd: list[str]) -> None:
    """Launch an application without flashing or attaching to a console window."""
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )


def _force_focus_hwnd(hwnd: int) -> bool:
    """Reliably bring a Windows window handle to the foreground."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW

        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        cur_tid = kernel32.GetCurrentThreadId()
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)

        if fg_tid and fg_tid != cur_tid:
            user32.AttachThreadInput(cur_tid, fg_tid, True)
        if target_tid and target_tid != cur_tid:
            user32.AttachThreadInput(cur_tid, target_tid, True)
        try:
            user32.keybd_event(0x12, 0, 0, 0)
            user32.keybd_event(0x12, 0, 2, 0)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if fg_tid and fg_tid != cur_tid:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
            if target_tid and target_tid != cur_tid:
                user32.AttachThreadInput(cur_tid, target_tid, False)

        time.sleep(0.2)
        return user32.GetForegroundWindow() == hwnd
    except Exception:
        logger.exception("Failed to focus hwnd=%s", hwnd)
        return False


def _focus_window_by_keyword(keyword: str) -> bool:
    """Bring the first matching open window to the foreground."""
    lowered = keyword.strip().lower()
    if not lowered:
        return False
    try:
        matches = [
            win
            for win in gw.getAllWindows()
            if win.title and lowered in win.title.lower()
        ]
        if not matches:
            return False
        # Prefer visible non-minimized windows first, then any match.
        matches.sort(key=lambda w: w.isMinimized)
        for win in matches:
            hwnd = getattr(win, "_hWnd", None)
            if hwnd and _force_focus_hwnd(hwnd):
                return True
        return False
    except Exception:
        logger.exception("Error finding window matching '%s'", keyword)
        return False


def _ensure_browser_focused(prefer_chrome: bool = True) -> bool:
    """Focus an open browser window, or launch Chrome if none is open."""
    keywords = ["google chrome", "chrome", "microsoft edge", "edge", "firefox", "brave"]
    if not prefer_chrome:
        keywords = ["microsoft edge", "google chrome", "chrome", "firefox", "brave"]

    for kw in keywords:
        if _focus_window_by_keyword(kw):
            return True

    chrome_exe = _resolve_chrome_executable()
    if chrome_exe:
        _launch_detached([chrome_exe])
        time.sleep(1.3)
        return _focus_window_by_keyword("chrome")

    try:
        os.startfile("msedge")
        time.sleep(1.3)
        return _focus_window_by_keyword("edge")
    except OSError:
        return False


def list_open_windows() -> str:
    """List titles of currently open Windows applications."""
    titles = [
        win.title.strip()
        for win in gw.getAllWindows()
        if win.title and win.title.strip() and win.title.strip() not in {"Program Manager", "Windows Input Experience"}
    ]
    if not titles:
        return "No open application windows found."
    return "Open windows: " + ", ".join(titles[:10])


def focus_application(app_name: str) -> str:
    """Bring an already-open application window to the foreground (or launch it if closed).

    Args:
        app_name: Window or application name (e.g., 'Chrome', 'WhatsApp', 'Notepad', 'VS Code').
    """
    cleaned = app_name.strip()
    if not cleaned:
        return "Please specify which application to focus."

    if _focus_window_by_keyword(cleaned):
        logger.info("Focused window matching '%s'", cleaned)
        return f"Switched to {cleaned}."

    return open_application(cleaned)


def open_application(app_name: str) -> str:
    """Open a Windows application by name.

    Supported apps include Notepad, Calculator, Chrome, Edge, VS Code, File Explorer,
    Terminal, PowerShell, Command Prompt, Paint, Task Manager, Settings, Word, Excel,
    WhatsApp, and Spotify.

    Args:
        app_name: Name of the application to open.
    """
    normalized = app_name.strip().lower()
    app_aliases = {
        "notepad": "notepad",
        "note pad": "notepad",
        "calculator": "calculator",
        "calc": "calculator",
        "chrome": "chrome",
        "google chrome": "chrome",
        "browser": "chrome",
        "edge": "edge",
        "microsoft edge": "edge",
        "vs code": "vscode",
        "vscode": "vscode",
        "visual studio code": "vscode",
        "code": "vscode",
        "file explorer": "explorer",
        "explorer": "explorer",
        "files": "explorer",
        "terminal": "terminal",
        "windows terminal": "terminal",
        "powershell": "powershell",
        "command prompt": "cmd",
        "cmd": "cmd",
        "paint": "paint",
        "mspaint": "paint",
        "task manager": "taskmgr",
        "settings": "settings",
        "windows settings": "settings",
        "word": "winword",
        "excel": "excel",
        "whatsapp": "whatsapp",
        "spotify": "spotify",
    }

    target = app_aliases.get(normalized)
    if target is None:
        return (
            f"Application '{app_name}' is not recognized. Try Notepad, Calculator, Chrome, "
            "Edge, VS Code, File Explorer, Terminal, Paint, Settings, Task Manager, or WhatsApp."
        )

    try:
        if target == "notepad":
            _launch_detached(["notepad.exe"])
        elif target == "calculator":
            _launch_detached(["calc.exe"])
        elif target == "chrome":
            chrome_exe = _resolve_chrome_executable()
            if chrome_exe:
                _launch_detached([chrome_exe])
            else:
                os.startfile("chrome")
        elif target == "edge":
            os.startfile("msedge")
        elif target == "vscode":
            vscode_exe = _resolve_vscode_executable()
            if not vscode_exe:
                return "Visual Studio Code was not found on this PC."
            _launch_detached([vscode_exe])
        elif target == "explorer":
            _launch_detached(["explorer.exe"])
        elif target == "terminal":
            wt_exe = shutil.which("wt")
            _launch_detached([wt_exe] if wt_exe else ["powershell.exe"])
        elif target == "powershell":
            _launch_detached(["powershell.exe"])
        elif target == "cmd":
            _launch_detached(["cmd.exe"])
        elif target == "paint":
            _launch_detached(["mspaint.exe"])
        elif target == "taskmgr":
            _launch_detached(["taskmgr.exe"])
        elif target == "settings":
            os.startfile("ms-settings:")
        elif target == "winword":
            os.startfile("winword")
        elif target == "excel":
            os.startfile("excel")
        elif target == "whatsapp":
            try:
                os.startfile("whatsapp:")
            except OSError:
                webbrowser.open("https://web.whatsapp.com", new=2)
        elif target == "spotify":
            os.startfile("spotify:")

        logger.info("Opened application: %s (%s)", app_name, target)
        return f"Opened {app_name}."
    except OSError as exc:
        logger.exception("Failed to open application %s", app_name)
        return f"Failed to open {app_name}: {exc}"


def _normalize_url(target: str) -> str:
    """Turn a website name or domain into a full HTTPS URL."""
    cleaned = target.strip()
    shortcuts = {
        "youtube": "https://www.youtube.com",
        "gmail": "https://mail.google.com",
        "google": "https://www.google.com",
        "github": "https://github.com",
        "whatsapp": "https://web.whatsapp.com",
        "whatsapp web": "https://web.whatsapp.com",
        "chatgpt": "https://chatgpt.com",
    }
    lowered = cleaned.lower()
    if lowered in shortcuts:
        return shortcuts[lowered]
    if lowered.startswith(("http://", "https://")):
        return cleaned
    if "." in cleaned and " " not in cleaned:
        return f"https://{cleaned}"
    return f"https://www.google.com/search?q={urllib.parse.quote_plus(cleaned)}"


def browser_action(action: str, target: str = "") -> str:
    """Control Chrome or the default web browser (tabs, windows, navigation).

    Supported actions:
    - 'new_tab': Open a new browser tab (optionally navigating to target URL/site).
    - 'new_window': Open a new browser window (optionally opening target URL/site).
    - 'incognito': Open a new incognito / private browser window.
    - 'close_tab': Close the current browser tab.
    - 'reopen_tab': Reopen the last closed browser tab.
    - 'next_tab': Switch to the next browser tab.
    - 'previous_tab': Switch to the previous browser tab.
    - 'refresh': Reload the active browser tab.
    - 'open_url': Open a website or URL in a new tab.

    Args:
        action: Browser action to perform.
        target: Optional website name, URL, or query to open in the tab/window.
    """
    normalized = action.strip().lower().replace("-", "_").replace(" ", "_")
    chrome_exe = _resolve_chrome_executable()

    if normalized in {"open_url", "navigate", "go_to", "new_tab"}:
        if normalized == "new_tab" and not target.strip():
            if chrome_exe:
                _launch_detached([chrome_exe, "chrome://newtab"])
                time.sleep(0.3)
                _focus_window_by_keyword("chrome")
            else:
                webbrowser.open_new_tab("about:blank")
            logger.info("Opened new browser tab directly")
            return "Opened a new browser tab."

        url = _normalize_url(target)
        if chrome_exe:
            _launch_detached([chrome_exe, url])
        else:
            webbrowser.open_new_tab(url)
        logger.info("Browser opened URL in new tab: %s", url)
        return f"Opened {target} in Chrome."

    if normalized == "new_window":
        if chrome_exe:
            cmd = [chrome_exe, "--new-window"]
            if target.strip():
                cmd.append(_normalize_url(target))
            _launch_detached(cmd)
            time.sleep(0.3)
            _focus_window_by_keyword("chrome")
            return f"Opened {target} in a new Chrome window." if target.strip() else "Opened a new Chrome window."
        if target.strip():
            webbrowser.open_new(_normalize_url(target))
            return f"Opened {target} in a new browser window."

    if normalized in {"incognito", "private_window"} and chrome_exe:
        cmd = [chrome_exe, "--incognito"]
        if target.strip():
            cmd.append(_normalize_url(target))
        _launch_detached(cmd)
        time.sleep(0.3)
        _focus_window_by_keyword("chrome")
        return "Opened a new Chrome incognito window."

    if not _ensure_browser_focused(prefer_chrome=True):
        return "Could not find or launch a web browser."

    shortcut_map: dict[str, tuple[tuple[str, ...], str]] = {
        "new_window": (("ctrl", "n"), "Opened a new browser window."),
        "incognito": (("ctrl", "shift", "n"), "Opened a new incognito window."),
        "private_window": (("ctrl", "shift", "n"), "Opened a new private window."),
        "close_tab": (("ctrl", "w"), "Closed the current browser tab."),
        "reopen_tab": (("ctrl", "shift", "t"), "Reopened the last closed tab."),
        "next_tab": (("ctrl", "tab"), "Switched to the next tab."),
        "previous_tab": (("ctrl", "shift", "tab"), "Switched to the previous tab."),
        "refresh": (("ctrl", "r"), "Refreshed the current tab."),
        "reload": (("ctrl", "r"), "Reloaded the current tab."),
    }

    spec = shortcut_map.get(normalized)
    if spec is None:
        return f"Unsupported browser action '{action}'."

    keys, message = spec
    pyautogui.hotkey(*keys)
    logger.info("Browser action '%s' executed via %s", normalized, "+".join(keys))
    return message


def window_action(action: str) -> str:
    """Control Windows desktop windows and take screenshots.

    Supported actions:
    - 'new_window': Open a new window in the active app (Ctrl+N).
    - 'minimize': Minimize the currently active window.
    - 'maximize': Maximize the currently active window.
    - 'close_window': Close the currently active window (Alt+F4).
    - 'switch_window': Switch to the previous window (Alt+Tab).
    - 'show_desktop': Minimize all windows to show the desktop (Win+D).
    - 'snap_left': Snap the active window to the left half of the screen.
    - 'snap_right': Snap the active window to the right half of the screen.
    - 'screenshot': Capture a full-screen screenshot locally.

    Args:
        action: Window management action to perform.
    """
    normalized = action.strip().lower().replace("-", "_").replace(" ", "_")

    if normalized == "screenshot":
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = SCREENSHOTS_DIR / f"screenshot_{stamp}.png"
        image = pyautogui.screenshot()
        image.save(str(out_path))
        logger.info("Saved screenshot to %s", out_path)
        return f"Saved screenshot as {out_path.name}."

    if normalized in {"minimize", "maximize"}:
        try:
            active = gw.getActiveWindow()
            if active is not None:
                if normalized == "minimize":
                    active.minimize()
                    return "Minimized the active window."
                active.maximize()
                return "Maximized the active window."
        except Exception:
            pass

    hotkey_map: dict[str, tuple[tuple[str, ...], str]] = {
        "new_window": (("ctrl", "n"), "Opened a new window."),
        "minimize": (("win", "down"), "Minimized the active window."),
        "maximize": (("win", "up"), "Maximized the active window."),
        "close_window": (("alt", "f4"), "Closed the active window."),
        "close": (("alt", "f4"), "Closed the active window."),
        "switch_window": (("alt", "tab"), "Switched windows."),
        "next_window": (("alt", "tab"), "Switched windows."),
        "show_desktop": (("win", "d"), "Showing the desktop."),
        "snap_left": (("win", "left"), "Snapped window to the left."),
        "snap_right": (("win", "right"), "Snapped window to the right."),
    }

    spec = hotkey_map.get(normalized)
    if spec is None:
        return f"Unsupported window action '{action}'."

    keys, message = spec
    pyautogui.hotkey(*keys)
    logger.info("Window action '%s' executed", normalized)
    return message


def type_text(text: str, press_enter: bool = False, target_app: str = "") -> str:
    """Type or paste text into an application window (for texting, notes, or forms).

    Args:
        text: The exact message or text to type into the active input box.
        press_enter: Set True to press Enter after typing (e.g., to send a chat message).
        target_app: Optional open application name to focus first (e.g., 'WhatsApp', 'Notepad', 'Chrome').
    """
    if not text:
        return "No text was provided to type."

    if target_app.strip():
        if not _focus_window_by_keyword(target_app):
            open_application(target_app)
            time.sleep(1.0)
            _focus_window_by_keyword(target_app)

    try:
        pyperclip.copy(text)
        time.sleep(0.06)
        pyautogui.hotkey("ctrl", "v")
    except Exception:
        pyautogui.write(text, interval=0.01)

    if press_enter:
        time.sleep(0.06)
        pyautogui.press("enter")

    logger.info("Typed text (%d chars, enter=%s, target=%s)", len(text), press_enter, target_app or "active")
    return "Typed and sent the message." if press_enter else "Typed the text."


def send_shortcut(keys: str, target_app: str = "") -> str:
    """Press a keyboard shortcut in the active window or a target app (e.g., 'ctrl+c', 'ctrl+s').

    Args:
        keys: Plus-separated key names such as 'ctrl+c', 'ctrl+v', 'ctrl+z', 'ctrl+s', or 'enter'.
        target_app: Optional open application name to focus first (e.g., 'Chrome', 'Notepad').
    """
    parts = [part.strip().lower() for part in keys.split("+") if part.strip()]
    if not parts:
        return "No keys specified."

    if target_app.strip():
        _focus_window_by_keyword(target_app)

    if len(parts) == 1:
        pyautogui.press(parts[0])
    else:
        pyautogui.hotkey(*parts)

    logger.info("Sent keyboard shortcut: %s (target=%s)", "+".join(parts), target_app or "active")
    return f"Pressed {' + '.join(parts)}."


def create_note(content: str, title: str = "", open_in_notepad: bool = False) -> str:
    """Save a text note locally in the JARVIS notes folder (works offline).

    Args:
        content: Text content of the note.
        title: Optional short filename/title for the note.
        open_in_notepad: Whether to open the saved note in Notepad.
    """
    cleaned = content.strip()
    if not cleaned:
        return "Note content cannot be empty."

    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    safe_title = re.sub(r"[^a-zA-Z0-9_-]+", "_", title.strip()).strip("_")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{safe_title}_{stamp}.txt" if safe_title else f"note_{stamp}.txt"
    note_path = NOTES_DIR / filename
    note_path.write_text(cleaned + "\n", encoding="utf-8")

    if open_in_notepad:
        _launch_detached(["notepad.exe", str(note_path)])

    logger.info("Saved local note: %s", note_path)
    return f"Saved note to {filename}."


def search_web(query: str) -> str:
    """Open a Google search in the default web browser.

    Args:
        query: Search terms to look up on Google.
    """
    cleaned = query.strip()
    if not cleaned:
        return "No search query was provided."
    if not is_online():
        return f"You are offline right now, so I cannot search Google for {cleaned}."

    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(cleaned)}"
    opened = webbrowser.open(url, new=2)
    logger.info("Web search for '%s' -> opened=%s", cleaned, opened)
    return f"Opened Google search results for {cleaned}."


def control_media(action: str) -> str:
    """Control system media playback and audio volume.

    Supported actions: volume up, volume down, mute, play/pause, next, previous.

    Args:
        action: Media or volume action to perform.
    """
    normalized = action.strip().lower().replace("_", " ").replace("-", " ")
    action_map: dict[str, tuple[str, int, str]] = {
        "volume up": ("volumeup", 3, "Increased system volume."),
        "up": ("volumeup", 3, "Increased system volume."),
        "louder": ("volumeup", 3, "Increased system volume."),
        "increase volume": ("volumeup", 3, "Increased system volume."),
        "volume down": ("volumedown", 3, "Decreased system volume."),
        "down": ("volumedown", 3, "Decreased system volume."),
        "quieter": ("volumedown", 3, "Decreased system volume."),
        "decrease volume": ("volumedown", 3, "Decreased system volume."),
        "mute": ("volumemute", 1, "Toggled audio mute."),
        "unmute": ("volumemute", 1, "Toggled audio mute."),
        "toggle mute": ("volumemute", 1, "Toggled audio mute."),
        "volume mute": ("volumemute", 1, "Toggled audio mute."),
        "play": ("playpause", 1, "Toggled media play or pause."),
        "pause": ("playpause", 1, "Toggled media play or pause."),
        "play pause": ("playpause", 1, "Toggled media play or pause."),
        "play/pause": ("playpause", 1, "Toggled media play or pause."),
        "playpause": ("playpause", 1, "Toggled media play or pause."),
        "resume": ("playpause", 1, "Toggled media play or pause."),
        "next": ("nexttrack", 1, "Skipped to the next track."),
        "next track": ("nexttrack", 1, "Skipped to the next track."),
        "previous": ("prevtrack", 1, "Returned to the previous track."),
        "prev": ("prevtrack", 1, "Returned to the previous track."),
        "previous track": ("prevtrack", 1, "Returned to the previous track."),
    }

    spec = action_map.get(normalized)
    if spec is None:
        return (
            f"Unsupported media action '{action}'. "
            "Use volume up, volume down, mute, or play/pause."
        )

    key, presses, message = spec
    pyautogui.press(key, presses=presses)
    logger.info("Media control: %s -> key=%s x%d", action, key, presses)
    return message


def get_system_status() -> str:
    """Return current Windows CPU usage, RAM usage, disk space, and battery percentage."""
    cpu_percent = psutil.cpu_percent(interval=0.4)
    memory = psutil.virtual_memory()
    ram_used_gb = memory.used / (1024**3)
    ram_total_gb = memory.total / (1024**3)
    disk = psutil.disk_usage(str(BASE_DIR.anchor or "C:\\"))
    disk_free_gb = disk.free / (1024**3)

    battery = psutil.sensors_battery()
    if battery is not None:
        plug_state = "plugged in" if battery.power_plugged else "on battery"
        battery_text = f"Battery is at {round(battery.percent)} percent and {plug_state}."
    else:
        battery_text = "No battery detected on this system."

    status = (
        f"CPU usage is {cpu_percent:.0f} percent. "
        f"RAM usage is {memory.percent:.0f} percent "
        f"({ram_used_gb:.1f} of {ram_total_gb:.1f} gigabytes used). "
        f"Free disk space is {disk_free_gb:.0f} gigabytes. "
        f"{battery_text}"
    )
    logger.info("System status: %s", status)
    return status


def lock_pc() -> str:
    """Lock the Windows workstation immediately."""
    result = ctypes.windll.user32.LockWorkStation()
    logger.info("LockWorkStation called -> result=%s", result)
    if result:
        return "Locking your PC now."
    return "Unable to lock the workstation."


_ACTIVE_ASSISTANT: "JarvisAssistant | None" = None


def set_language(language: str) -> str:
    """Switch JARVIS speech recognition and response language mode.

    Args:
        language: 'auto' (English + Hindi), 'en' (English), or 'hi' (Hindi / हिन्दी).
    """
    normalized = language.strip().lower()
    mapping = {
        "auto": "auto",
        "both": "auto",
        "bilingual": "auto",
        "en": "en",
        "english": "en",
        "hi": "hi",
        "hindi": "hi",
        "हिन्दी": "hi",
        "हिंदी": "hi",
    }
    mode = mapping.get(normalized)
    if mode is None:
        return "Supported languages are English, Hindi, or Auto."

    if _ACTIVE_ASSISTANT is not None:
        _ACTIVE_ASSISTANT.set_language_mode(mode)

    if mode == "hi":
        return "अब मैं हिंदी मोड में हूँ। बताइए क्या मदद करूँ?"
    if mode == "en":
        return "Switched to English mode."
    return "Switched to Auto mode supporting both English and Hindi."


TOOLS = [
    open_application,
    focus_application,
    list_open_windows,
    browser_action,
    window_action,
    type_text,
    send_shortcut,
    create_note,
    search_web,
    control_media,
    get_system_status,
    lock_pc,
    set_language,
]


# ---------------------------------------------------------------------------
# Offline Command Router (zero-internet local intelligence: English + Hindi)
# ---------------------------------------------------------------------------

def try_handle_offline_command(raw_command: str) -> str | None:
    """Handle local Windows commands offline without calling the cloud AI.

    Supports English, Hindi (Devanagari), and Hinglish commands.
    Returns a spoken response string if matched, or None to fall through to Gemini.
    """
    cmd = raw_command.strip()
    lower = cmd.lower()
    if not lower:
        return None

    # Language switching
    if any(p in lower for p in ("hindi mode", "speak in hindi", "switch to hindi", "hindi mein", "हिंदी मोड", "हिंदी में")):
        return set_language("hi")
    if any(p in lower for p in ("english mode", "speak in english", "switch to english", "english mein", "अंग्रेजी में")):
        return set_language("en")
    if any(p in lower for p in ("auto mode", "bilingual mode", "both languages")):
        return set_language("auto")

    # Greetings & time/date (English + Hindi)
    if lower in {"hello", "hi", "hey", "good morning", "good afternoon", "good evening"}:
        return "Hello sir, I am ready."
    if any(p in lower for p in ("नमस्ते", "नमस्कार", "namaste", "kaise ho")):
        return "नमस्ते! मैं जार्विस हूँ, बताइए आपकी क्या मदद करूँ?"
    if any(p in lower for p in ("what time", "samay", "kitne baje", "समय", "कितने बजे")) or lower == "time":
        now_str = datetime.now().strftime("%I:%M %p").lstrip("0")
        if any(p in lower for p in ("samay", "kitne baje", "समय", "कितने बजे")):
            return f"अभी समय {now_str} हुआ है।"
        return f"The time is {now_str}."
    if any(p in lower for p in ("what date", "today's date", "tarikh", "तारीख", "आज की तारीख")) or lower == "date":
        today_str = datetime.now().strftime("%A, %B %d, %Y")
        if any(p in lower for p in ("tarikh", "तारीख")):
            return f"आज की तारीख {today_str} है।"
        return f"Today is {today_str}."

    # Browser tabs & windows
    if any(p in lower for p in ("incognito", "private window", "इनकॉग्निटो")):
        return browser_action("incognito")
    if any(p in lower for p in ("new chrome tab", "new tab", "open tab", "open a tab", "naya tab", "नया टैब", "टैब खोलो")):
        return browser_action("new_tab")
    if any(p in lower for p in ("close tab", "close this tab", "टैब बंद")):
        return browser_action("close_tab")
    if any(p in lower for p in ("reopen tab", "reopen closed tab")):
        return browser_action("reopen_tab")
    if any(p in lower for p in ("next tab", "switch tab", "अगला टैब")):
        return browser_action("next_tab")
    if any(p in lower for p in ("previous tab", "last tab", "पिछला टैब")):
        return browser_action("previous_tab")
    if any(p in lower for p in ("refresh page", "reload page", "refresh tab", "रिफ्रेश")):
        return browser_action("refresh")
    if any(p in lower for p in ("new chrome window", "new browser window")):
        return browser_action("new_window")

    # Window management & screenshots
    if any(p in lower for p in ("new window", "open window", "open a window", "naya window", "नया विंडो")):
        return window_action("new_window")
    if any(p in lower for p in ("take screenshot", "take a screenshot", "screenshot", "स्क्रीनशॉट")):
        return window_action("screenshot")
    if "minimize" in lower or "मिनिमाइज" in lower:
        return window_action("minimize")
    if "maximize" in lower or "मैक्सिमाइज" in lower:
        return window_action("maximize")
    if any(p in lower for p in ("close window", "close this window", "close this", "इसे बंद करो", "विंडो बंद")):
        return window_action("close_window")
    if any(p in lower for p in ("list windows", "open windows", "what windows are open")):
        return list_open_windows()
    for prefix in ("switch to ", "focus ", "go to "):
        if lower.startswith(prefix) and len(cmd) > len(prefix):
            return focus_application(cmd[len(prefix) :].strip())
    if any(p in lower for p in ("switch window", "next window")):
        return window_action("switch_window")
    if any(p in lower for p in ("show desktop", "hide all windows", "डेस्कटॉप दिखाओ")):
        return window_action("show_desktop")
    if "snap left" in lower:
        return window_action("snap_left")
    if "snap right" in lower:
        return window_action("snap_right")

    # Texting / typing into active window
    for prefix in ("send message ", "text ", "send text ", "मैसेज भेजो ", "लिखकर भेजो "):
        if lower.startswith(prefix) and len(cmd) > len(prefix):
            return type_text(cmd[len(prefix) :].strip(), press_enter=True)
    for prefix in ("type ", "write ", "लिखो ", "टाइप करो "):
        if lower.startswith(prefix) and len(cmd) > len(prefix):
            return type_text(cmd[len(prefix) :].strip(), press_enter=False)

    # Notes (offline)
    for prefix in ("take a note ", "save note ", "note ", "नोट लिखो ", "नोट सेव करो "):
        if lower.startswith(prefix) and len(cmd) > len(prefix):
            return create_note(cmd[len(prefix) :].strip(), open_in_notepad=True)

    # Quick shortcuts
    shortcut_phrases = {
        "copy": "ctrl+c",
        "paste": "ctrl+v",
        "undo": "ctrl+z",
        "save": "ctrl+s",
        "select all": "ctrl+a",
        "press enter": "enter",
    }
    if lower in shortcut_phrases:
        return send_shortcut(shortcut_phrases[lower])

    # System status, lock, media (English + Hindi)
    if any(p in lower for p in ("system status", "battery", "cpu", "ram", "memory", "बैटरी", "सिस्टम स्टेटस")):
        return get_system_status()
    if any(p in lower for p in ("lock pc", "lock my pc", "lock computer", "lock screen", "कंप्यूटर लॉक", "लॉक करो")):
        return lock_pc()
    if any(p in lower for p in ("volume up", "louder", "increase volume", "आवाज बढ़ाओ", "वॉल्यूम बढ़ाओ", "awaaz badhao")):
        return control_media("volume up")
    if any(p in lower for p in ("volume down", "quieter", "decrease volume", "आवाज कम", "वॉल्यूम कम", "awaaz kam")):
        return control_media("volume down")
    if lower in {"mute", "unmute", "चुप"} or any(p in lower for p in ("mute volume", "आवाज बंद")):
        return control_media("mute")
    if lower in {"play", "pause", "play pause", "resume", "चलाओ", "रोको"}:
        return control_media("play pause")
    if lower in {"next track", "next song", "अगला गाना"}:
        return control_media("next")
    if lower in {"previous track", "previous song", "पिछला गाना"}:
        return control_media("previous")

    # Search web
    for prefix in ("search for ", "search ", "google ", "सर्च करो "):
        if lower.startswith(prefix) and len(cmd) > len(prefix):
            return search_web(cmd[len(prefix) :].strip())

    # Hindi "<app> खोलो" pattern
    for suffix in (" खोलो", " kholo", " चालू करो"):
        if lower.endswith(suffix) and len(cmd) > len(suffix):
            target = cmd[: -len(suffix)].strip()
            app_hindi_map = {
                "क्रोम": "chrome",
                "गूगल क्रोम": "chrome",
                "नोटपैड": "notepad",
                "कैलकुलेटर": "calculator",
                "व्हाट्सएप": "whatsapp",
                "यूट्यूब": "youtube",
                "फ़ाइल एक्सप्लोरर": "explorer",
                "फाइल एक्सप्लोरर": "explorer",
                "टर्मिनल": "terminal",
                "सेटिंग्स": "settings",
                "स्पॉटिफाई": "spotify",
            }
            mapped = app_hindi_map.get(target.lower(), target)
            if mapped in {"youtube", "gmail", "github", "whatsapp web", "google"} or "." in mapped:
                if not is_online():
                    return "आप अभी ऑफलाइन हैं, इसलिए वेबसाइट नहीं खुल सकती।"
                return browser_action("open_url", mapped)
            return open_application(mapped)

    # Open website or application
    for prefix in ("open ", "launch "):
        if lower.startswith(prefix) and len(cmd) > len(prefix):
            target = cmd[len(prefix) :].strip()
            target_lower = target.lower()
            if target_lower in {"youtube", "gmail", "github", "whatsapp web", "google"} or "." in target_lower:
                if not is_online():
                    return f"You are offline, so I cannot open {target} in the browser."
                return browser_action("open_url", target)
            return open_application(target)

    return None


# ---------------------------------------------------------------------------
# Hybrid Voice Output (edge-tts online -> pyttsx3 SAPI5 offline fallback)
# ---------------------------------------------------------------------------

def sanitize_for_speech(text: str) -> str:
    """Remove markdown formatting symbols so TTS sounds natural."""
    cleaned = re.sub(r"[*_`#~>|]", "", text)
    cleaned = re.sub(r"^\s*[-+]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def contains_devanagari(text: str) -> bool:
    """Return True if text contains Hindi Devanagari characters."""
    return bool(re.search(r"[\u0900-\u097F]", text))


def select_tts_voice(text: str) -> str:
    """Choose Hindi or English edge-tts neural voice based on response script."""
    return HI_TTS_VOICE if contains_devanagari(text) else EN_TTS_VOICE


async def _synthesize_mp3(text: str, output_path: Path, voice: str | None = None) -> None:
    """Generate speech audio to an MP3 file using edge-tts."""
    chosen_voice = voice or select_tts_voice(text)
    communicate = edge_tts.Communicate(text, chosen_voice)
    await communicate.save(str(output_path))


class VoiceSpeaker:
    """Plays synthesized speech via edge-tts online (EN/HI) or Windows SAPI5 offline."""

    def __init__(self) -> None:
        pygame.mixer.init()
        self._sapi_engine = None
        self._sapi_initialized = False

    def _ensure_sapi_engine(self):
        if self._sapi_initialized:
            return self._sapi_engine
        self._sapi_initialized = True
        try:
            try:
                import comtypes

                comtypes.CoInitialize()
            except Exception:
                pass
            engine = pyttsx3.init()
            engine.setProperty("rate", 175)
            voices = engine.getProperty("voices") or []
            male_voice = next(
                (v for v in voices if "david" in v.name.lower()),
                voices[0] if voices else None,
            )
            if male_voice is not None:
                engine.setProperty("voice", male_voice.id)
            self._sapi_engine = engine
        except Exception:
            logger.exception("Failed to initialize offline SAPI5 TTS engine")
            self._sapi_engine = None
        return self._sapi_engine

    def _speak_offline(self, spoken: str) -> None:
        engine = self._ensure_sapi_engine()
        if engine is None:
            return
        engine.say(spoken)
        engine.runAndWait()

    def _speak_online(self, spoken: str) -> bool:
        fd, temp_name = tempfile.mkstemp(prefix="jarvis_tts_", suffix=".mp3")
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            voice = select_tts_voice(spoken)
            asyncio.run(_synthesize_mp3(spoken, temp_path, voice=voice))
            pygame.mixer.music.load(str(temp_path))
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                time.sleep(0.05)
            return True
        except Exception as exc:
            logger.warning("Online edge-tts failed (%s); falling back to offline voice", exc)
            return False
        finally:
            try:
                pygame.mixer.music.stop()
                pygame.mixer.music.unload()
            except Exception:
                pass
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def speak(self, text: str) -> None:
        """Synthesize and play spoken output synchronously."""
        spoken = sanitize_for_speech(text)
        if not spoken:
            return

        logger.info("JARVIS: %s", spoken)
        if is_online():
            if not self._speak_online(spoken):
                self._speak_offline(spoken)
        else:
            self._speak_offline(spoken)
        time.sleep(0.15)

    def close(self) -> None:
        """Shut down audio resources cleanly."""
        try:
            if self._sapi_engine is not None:
                self._sapi_engine.stop()
        except Exception:
            pass
        try:
            pygame.mixer.quit()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Wake Word & Hybrid Speech Recognition (English + Hindi, Online + Offline)
# ---------------------------------------------------------------------------

def extract_command(transcript: str) -> str | None:
    """Check for English/Hindi wake word ('jarvis' / 'जार्विस') and strip it."""
    wake_pattern = "|".join(re.escape(w) for w in WAKE_WORDS)
    match = re.search(rf"(?:^|\s)(?:{wake_pattern})(?:[\s,.:;!?-]+|$)", transcript, flags=re.IGNORECASE)
    if not match:
        return None
    return transcript[match.end() :].strip()


class JarvisAssistant:
    """Main JARVIS voice assistant controller with Desktop UI, Hindi/English & Offline modes."""

    def __init__(self, api_key: str | None, ui=None) -> None:
        global _ACTIVE_ASSISTANT
        _ACTIVE_ASSISTANT = self

        self.api_key = api_key
        self.ui = ui
        self.model = GEMINI_MODEL
        self.client = genai.Client(api_key=api_key) if api_key else None
        self.config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            tools=TOOLS,
            temperature=0.6,
        )
        self.chat = self._create_chat() if self.client is not None else None
        self.speaker = VoiceSpeaker()
        self.recognizer = sr.Recognizer()
        self.recognizer.dynamic_energy_threshold = True
        self.recognizer.pause_threshold = 0.8
        self.language_mode = os.getenv("JARVIS_LANGUAGE", "auto").strip().lower()
        if self.language_mode not in {"auto", "en", "hi"}:
            self.language_mode = "auto"

        self.mic_paused = False
        self.stop_event = threading.Event()
        self._action_lock = threading.Lock()
        self._vosk_models: dict[str, vosk.Model] = self._load_vosk_models()

    @staticmethod
    def _load_vosk_models() -> dict[str, vosk.Model]:
        models: dict[str, vosk.Model] = {}
        vosk.SetLogLevel(-1)
        for lang, model_dir in (("en", VOSK_EN_DIR), ("hi", VOSK_HI_DIR)):
            if model_dir.is_dir():
                try:
                    models[lang] = vosk.Model(str(model_dir))
                    logger.info("Loaded offline %s Vosk speech model from %s", lang.upper(), model_dir)
                except Exception:
                    logger.exception("Failed to load offline %s Vosk speech model", lang.upper())
        return models

    def set_language_mode(self, mode: str) -> None:
        if mode in {"auto", "en", "hi"}:
            self.language_mode = mode
            logger.info("Language mode changed to %s", mode)
            if self.ui is not None:
                self.ui.post_language(mode)

    def cycle_language_mode(self) -> str:
        order = ("auto", "en", "hi")
        idx = order.index(self.language_mode) if self.language_mode in order else 0
        next_mode = order[(idx + 1) % len(order)]
        self.set_language_mode(next_mode)
        return next_mode

    def toggle_mic_paused(self) -> bool:
        self.mic_paused = not self.mic_paused
        if self.ui is not None:
            status = "Microphone paused" if self.mic_paused else "Listening..."
            color = "#FFB020" if self.mic_paused else "#00D4FF"
            self.ui.post_status(status, color)
        return self.mic_paused

    def request_stop(self) -> None:
        self.stop_event.set()

    def _create_chat(self):
        if self.client is None:
            return None
        return self.client.chats.create(model=self.model, config=self.config)

    def _transcribe_vosk(self, audio: sr.AudioData, lang: str) -> str | None:
        model = self._vosk_models.get(lang) or self._vosk_models.get("en") or self._vosk_models.get("hi")
        if model is None:
            return None
        rec = vosk.KaldiRecognizer(model, 16000)
        pcm_data = audio.get_raw_data(convert_rate=16000, convert_width=2)
        rec.AcceptWaveform(pcm_data)
        result = json.loads(rec.FinalResult())
        text = result.get("text", "").strip()
        return text or None

    def _transcribe_audio(self, audio: sr.AudioData) -> str | None:
        """Transcribe captured audio (English + Hindi) using Google online or Vosk offline."""
        google_lang = "hi-IN" if self.language_mode == "hi" else "en-IN"
        vosk_lang = "hi" if self.language_mode == "hi" else "en"

        if is_online():
            try:
                return self.recognizer.recognize_google(audio, language=google_lang)
            except sr.UnknownValueError:
                return None
            except sr.RequestError as exc:
                logger.warning("Google STT failed (%s); falling back to offline Vosk", exc)

        return self._transcribe_vosk(audio, vosk_lang)

    def process_command(self, command: str) -> str:
        """Execute local commands offline or route general queries through Gemini."""
        logger.info("Command: %s", command)

        # Offline-first mode when offline or without an API key
        if not is_online() or self.chat is None:
            offline_reply = try_handle_offline_command(command)
            if offline_reply is not None:
                return offline_reply
            if not is_online():
                if self.language_mode == "hi" or contains_devanagari(command):
                    return "मैं अभी ऑफलाइन मोड में हूँ। आप ऐप खोलने, नया टैब खोलने, टाइप करने, स्क्रीनशॉट या सिस्टम स्टेटस के लिए बोल सकते हैं।"
                return (
                    "I am in offline mode. I can open apps, open new browser tabs or windows, "
                    "type text, take screenshots, save notes, control media, check system status, or lock your PC."
                )
            return "Gemini API key is not configured for online questions, though offline PC commands work."

        try:
            response = self.chat.send_message(command)
            reply = (response.text or "").strip()
            return reply or "Done."
        except Exception as exc:
            err_text = str(exc)
            if "404" in err_text and "NOT_FOUND" in err_text and self.model != FALLBACK_GEMINI_MODEL:
                logger.warning(
                    "Model %s unavailable for this API key; switching to %s",
                    self.model,
                    FALLBACK_GEMINI_MODEL,
                )
                self.model = FALLBACK_GEMINI_MODEL
                self.chat = self._create_chat()
                try:
                    response = self.chat.send_message(command)
                    reply = (response.text or "").strip()
                    return reply or "Done."
                except Exception:
                    pass

            logger.warning("Gemini request failed (%s); trying local offline router", exc)
            offline_reply = try_handle_offline_command(command)
            if offline_reply is not None:
                return offline_reply
            self.chat = self._create_chat()
            return "Sorry, I ran into an error processing that request."

    def handle_text_command(self, command: str) -> None:
        """Process a command typed into the Desktop Assistant UI."""
        cleaned = command.strip()
        if not cleaned:
            return
        stripped = extract_command(cleaned)
        final_cmd = stripped if stripped else cleaned

        with self._action_lock:
            if self.ui is not None:
                self.ui.post_network(is_online())
                self.ui.post_log("YOU", final_cmd)
                self.ui.post_status("Thinking...", "#FFB020")
            reply = self.process_command(final_cmd)
            if self.ui is not None:
                self.ui.post_log("JARVIS", reply)
                self.ui.post_status("Speaking...", "#00D4FF")
            self.speaker.speak(reply)
            if self.ui is not None and not self.stop_event.is_set():
                status = "Microphone paused" if self.mic_paused else "Listening..."
                self.ui.post_status(status, "#FFB020" if self.mic_paused else "#00D4FF")

    def _speak_while_mic_paused(self, source: sr.Microphone, text: str) -> None:
        """Pause microphone capture while speaking so JARVIS never hears its own TTS."""
        stream = getattr(getattr(source, "stream", None), "pyaudio_stream", None)
        if stream is not None:
            try:
                if not stream.is_stopped():
                    stream.stop_stream()
            except Exception:
                pass
        try:
            self.speaker.speak(text)
        finally:
            if stream is not None:
                try:
                    if stream.is_stopped():
                        stream.start_stream()
                except Exception:
                    pass

    def _listen_once(
        self,
        source: sr.Microphone,
        timeout: float | None = None,
        phrase_time_limit: float = 10.0,
    ) -> str | None:
        """Capture and transcribe one spoken phrase (online or offline)."""
        try:
            audio = self.recognizer.listen(
                source, timeout=timeout, phrase_time_limit=phrase_time_limit
            )
            transcript = self._transcribe_audio(audio)
            if transcript:
                logger.debug("Heard: %s", transcript)
            return transcript
        except sr.WaitTimeoutError:
            return None
        except Exception as exc:
            logger.warning("Audio capture/transcription error: %s", exc)
            time.sleep(0.5)
            return None

    def run(self) -> None:
        """Continuously listen for the wake word and execute voice commands."""
        online = is_online()
        mode = "online + offline ready" if online else "offline mode"
        logger.info("Starting JARVIS (%s, model=%s, lang=%s)", mode, self.model, self.language_mode)

        try:
            with sr.Microphone() as source:
                if self.ui is not None:
                    self.ui.post_network(online)
                    self.ui.post_status("Calibrating microphone...", "#FFB020")
                logger.info("Calibrating microphone for ambient noise...")
                self.recognizer.adjust_for_ambient_noise(source, duration=1.0)
                greeting = (
                    "Jarvis is online and ready."
                    if online
                    else "Jarvis is ready in offline mode."
                )
                with self._action_lock:
                    if self.ui is not None:
                        self.ui.post_log("JARVIS", greeting)
                        self.ui.post_status("Speaking...", "#00D4FF")
                    self._speak_while_mic_paused(source, greeting)

                while not self.stop_event.is_set():
                    online_now = is_online()
                    if self.ui is not None:
                        self.ui.post_network(online_now)
                        if self.mic_paused:
                            self.ui.post_status("Microphone paused", "#FFB020")
                        else:
                            self.ui.post_status("Listening (EN + HI)...", "#00D4FF")

                    if self.mic_paused:
                        time.sleep(0.25)
                        continue

                    transcript = self._listen_once(
                        source, timeout=3.0, phrase_time_limit=12.0
                    )
                    if not transcript or self.stop_event.is_set():
                        continue

                    command = extract_command(transcript)
                    if command is None:
                        continue

                    if not command:
                        with self._action_lock:
                            ack = "जी?" if self.language_mode == "hi" else "Yes?"
                            if self.ui is not None:
                                self.ui.post_log("JARVIS", ack)
                            self._speak_while_mic_paused(source, ack)
                        follow_up = self._listen_once(
                            source, timeout=6.0, phrase_time_limit=12.0
                        )
                        if not follow_up:
                            continue
                        stripped = extract_command(follow_up)
                        command = stripped if stripped else follow_up.strip()

                    if not command:
                        continue

                    if command.lower() in {"exit", "quit", "go to sleep", "shut down jarvis", "बंद हो जाओ"}:
                        with self._action_lock:
                            bye = "Going offline. Goodbye."
                            if self.ui is not None:
                                self.ui.post_log("JARVIS", bye)
                            self._speak_while_mic_paused(source, bye)
                        if self.ui is not None:
                            self.ui.post_quit()
                        break

                    with self._action_lock:
                        if self.ui is not None:
                            self.ui.post_log("YOU", command)
                            self.ui.post_status("Thinking...", "#FFB020")
                        reply = self.process_command(command)
                        if self.ui is not None:
                            self.ui.post_log("JARVIS", reply)
                            self.ui.post_status("Speaking...", "#00D4FF")
                        self._speak_while_mic_paused(source, reply)
        except KeyboardInterrupt:
            logger.info("JARVIS stopped by keyboard interrupt.")
        except Exception:
            logger.exception("Fatal error in JARVIS main loop")
        finally:
            self.speaker.close()
            logger.info("JARVIS shut down cleanly.")


def load_api_key() -> str | None:
    """Load GEMINI_API_KEY from .env if configured."""
    load_dotenv(dotenv_path=ENV_PATH)
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key or key == "your_gemini_api_key_here":
        return None
    return key


def main() -> int:
    """Application entry point."""
    headless = "--headless" in sys.argv or os.getenv("JARVIS_NO_UI", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    api_key = load_api_key()
    if not api_key:
        logger.warning("GEMINI_API_KEY not configured; running local offline commands only.")

    if headless:
        assistant = JarvisAssistant(api_key=api_key)
        assistant.run()
        return 0

    from desktop_ui import JarvisDesktopApp

    assistant_holder: dict[str, JarvisAssistant | None] = {"instance": None}

    def on_command(cmd: str) -> None:
        inst = assistant_holder["instance"]
        if inst is not None:
            inst.handle_text_command(cmd)

    def on_toggle_mic() -> bool:
        inst = assistant_holder["instance"]
        return inst.toggle_mic_paused() if inst is not None else False

    def on_cycle_language() -> str:
        inst = assistant_holder["instance"]
        return inst.cycle_language_mode() if inst is not None else "auto"

    def on_set_language(lang: str) -> None:
        inst = assistant_holder["instance"]
        if inst is not None:
            inst.set_language_mode(lang)

    def on_quit() -> None:
        inst = assistant_holder["instance"]
        if inst is not None:
            inst.request_stop()

    ui = JarvisDesktopApp(
        on_command=on_command,
        on_toggle_mic=on_toggle_mic,
        on_cycle_language=on_cycle_language,
        on_set_language=on_set_language,
        on_quit=on_quit,
        initial_language=os.getenv("JARVIS_LANGUAGE", "auto").strip().lower() or "auto",
    )
    assistant = JarvisAssistant(api_key=api_key, ui=ui)
    assistant_holder["instance"] = assistant

    worker = threading.Thread(target=assistant.run, daemon=True)
    worker.start()
    ui.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
