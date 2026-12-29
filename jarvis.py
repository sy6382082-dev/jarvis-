"""JARVIS - Production-ready Windows desktop voice assistant."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import edge_tts
import psutil
import pyautogui
import pygame
import speech_recognition as sr
from dotenv import load_dotenv
from google import genai
from google.genai import types

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
LOG_PATH = BASE_DIR / "jarvis.log"

WAKE_WORD = "jarvis"
TTS_VOICE = "en-US-ChristopherNeural"
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
FALLBACK_GEMINI_MODEL = "gemini-3.5-flash-lite"

# Prevent FailSafeException if the cursor rests at screen corner (0, 0) during media keys.
pyautogui.FAILSAFE = False

SYSTEM_INSTRUCTION = (
    "You are JARVIS, a helpful, intelligent Windows desktop voice assistant. "
    "Your responses will be spoken aloud through text-to-speech. "
    "Keep every reply concise (1 to 3 short sentences). "
    "Use plain conversational text only with NO markdown symbols, asterisks, bullet points, "
    "backticks, or emojis. "
    "Use your available local PC control tools whenever the user asks to open applications, "
    "search the web, control media or volume, check system status, or lock the computer."
)


def setup_logging() -> logging.Logger:
    """Configure rotating file logging (and console logging when stdout/stderr exist)."""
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


# ---------------------------------------------------------------------------
# Local PC Control Tools (Gemini Function Calling)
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


def open_application(app_name: str) -> str:
    """Open a common Windows application by name.

    Supported apps: Notepad, Calculator, Chrome, VS Code, File Explorer, Terminal.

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
    }

    target = app_aliases.get(normalized)
    if target is None:
        return (
            f"Application '{app_name}' is not in the supported list "
            "(Notepad, Calculator, Chrome, VS Code, File Explorer, Terminal)."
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

        logger.info("Opened application: %s (%s)", app_name, target)
        return f"Opened {app_name}."
    except OSError as exc:
        logger.exception("Failed to open application %s", app_name)
        return f"Failed to open {app_name}: {exc}"


def search_web(query: str) -> str:
    """Open a Google search in the default web browser.

    Args:
        query: Search terms to look up on Google.
    """
    cleaned = query.strip()
    if not cleaned:
        return "No search query was provided."

    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(cleaned)}"
    opened = webbrowser.open(url, new=2)
    logger.info("Web search for '%s' -> opened=%s", cleaned, opened)
    if opened:
        return f"Opened Google search results for {cleaned}."
    return f"Attempted to open Google search for {cleaned}."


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
    """Return current Windows CPU usage, RAM usage, and battery percentage."""
    cpu_percent = psutil.cpu_percent(interval=0.5)
    memory = psutil.virtual_memory()
    ram_used_gb = memory.used / (1024**3)
    ram_total_gb = memory.total / (1024**3)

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


TOOLS = [
    open_application,
    search_web,
    control_media,
    get_system_status,
    lock_pc,
]


# ---------------------------------------------------------------------------
# Voice Output (edge-tts + pygame.mixer)
# ---------------------------------------------------------------------------

def sanitize_for_speech(text: str) -> str:
    """Remove markdown formatting symbols so TTS sounds natural."""
    cleaned = re.sub(r"[*_`#~>|]", "", text)
    cleaned = re.sub(r"^\s*[-+]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


async def _synthesize_mp3(text: str, output_path: Path) -> None:
    """Generate speech audio to an MP3 file using edge-tts."""
    communicate = edge_tts.Communicate(text, TTS_VOICE)
    await communicate.save(str(output_path))


class VoiceSpeaker:
    """Plays synthesized speech through pygame.mixer."""

    def __init__(self) -> None:
        pygame.mixer.init()

    def speak(self, text: str) -> None:
        """Synthesize and play spoken output synchronously."""
        spoken = sanitize_for_speech(text)
        if not spoken:
            return

        logger.info("JARVIS: %s", spoken)
        fd, temp_name = tempfile.mkstemp(prefix="jarvis_tts_", suffix=".mp3")
        os.close(fd)
        temp_path = Path(temp_name)

        try:
            asyncio.run(_synthesize_mp3(spoken, temp_path))
            pygame.mixer.music.load(str(temp_path))
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                time.sleep(0.05)
        except Exception:
            logger.exception("TTS playback failed")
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
            time.sleep(0.15)

    def close(self) -> None:
        """Shut down pygame mixer resources cleanly."""
        try:
            pygame.mixer.quit()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Wake Word & Speech Recognition
# ---------------------------------------------------------------------------

def extract_command(transcript: str) -> str | None:
    """Check for the wake word 'jarvis' and strip it from the transcript.

    Returns:
        The remaining command string (possibly empty if only the wake word was spoken),
        or None if the wake word was not detected.
    """
    match = re.search(rf"\b{WAKE_WORD}\b[\s,.:;!?-]*", transcript, flags=re.IGNORECASE)
    if not match:
        return None
    return transcript[match.end() :].strip()


class JarvisAssistant:
    """Main JARVIS voice assistant controller."""

    def __init__(self, api_key: str) -> None:
        self.client = genai.Client(api_key=api_key)
        self.model = GEMINI_MODEL
        self.config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            tools=TOOLS,
            temperature=0.6,
        )
        self.chat = self._create_chat()
        self.speaker = VoiceSpeaker()
        self.recognizer = sr.Recognizer()
        self.recognizer.dynamic_energy_threshold = True
        self.recognizer.pause_threshold = 0.8

    def _create_chat(self):
        return self.client.chats.create(model=self.model, config=self.config)

    def process_command(self, command: str) -> str:
        """Send a user command to Gemini and return the spoken reply."""
        logger.info("Command: %s", command)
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
                    logger.exception("Gemini fallback request failed; resetting chat session")
                    self.chat = self._create_chat()
                    return "Sorry, I ran into an error processing that request."

            logger.exception("Gemini request failed; resetting chat session")
            self.chat = self._create_chat()
            return "Sorry, I ran into an error processing that request."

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
        """Capture and transcribe one spoken phrase via Google Speech Recognition."""
        try:
            audio = self.recognizer.listen(
                source, timeout=timeout, phrase_time_limit=phrase_time_limit
            )
            transcript = self.recognizer.recognize_google(audio)
            logger.debug("Heard: %s", transcript)
            return transcript
        except sr.WaitTimeoutError:
            return None
        except sr.UnknownValueError:
            return None
        except sr.RequestError as exc:
            logger.warning("Speech recognition service error: %s", exc)
            time.sleep(1.0)
            return None

    def run(self) -> None:
        """Continuously listen for the wake word and execute voice commands."""
        logger.info("Starting JARVIS (model=%s, voice=%s)", self.model, TTS_VOICE)
        try:
            with sr.Microphone() as source:
                logger.info("Calibrating microphone for ambient noise...")
                self.recognizer.adjust_for_ambient_noise(source, duration=1.0)
                self._speak_while_mic_paused(source, "Jarvis is online and ready.")

                while True:
                    transcript = self._listen_once(
                        source, timeout=5.0, phrase_time_limit=12.0
                    )
                    if not transcript:
                        continue

                    command = extract_command(transcript)
                    if command is None:
                        continue

                    if not command:
                        self._speak_while_mic_paused(source, "Yes?")
                        follow_up = self._listen_once(
                            source, timeout=6.0, phrase_time_limit=12.0
                        )
                        if not follow_up:
                            continue
                        stripped = extract_command(follow_up)
                        command = stripped if stripped else follow_up.strip()

                    if not command:
                        continue

                    if command.lower() in {"exit", "quit", "go to sleep", "shut down jarvis"}:
                        self._speak_while_mic_paused(source, "Going offline. Goodbye.")
                        break

                    reply = self.process_command(command)
                    self._speak_while_mic_paused(source, reply)
        except KeyboardInterrupt:
            logger.info("JARVIS stopped by keyboard interrupt.")
        except Exception:
            logger.exception("Fatal error in JARVIS main loop")
        finally:
            self.speaker.close()
            logger.info("JARVIS shut down cleanly.")


def load_api_key() -> str | None:
    """Load GEMINI_API_KEY from .env and verify it is configured."""
    load_dotenv(dotenv_path=ENV_PATH)
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key or key == "your_gemini_api_key_here":
        return None
    return key


def main() -> int:
    """Application entry point."""
    api_key = load_api_key()
    if not api_key:
        message = (
            "Gemini API key is not configured. "
            f"Please set GEMINI_API_KEY in {ENV_PATH}."
        )
        logger.error(message)
        speaker = VoiceSpeaker()
        speaker.speak("Jarvis is missing a Gemini API key. Please add it to the env file.")
        speaker.close()
        return 1

    assistant = JarvisAssistant(api_key=api_key)
    assistant.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
