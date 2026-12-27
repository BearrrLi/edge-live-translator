"""Start and stop the local Ollama service on demand."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time

OLLAMA_HOST = "127.0.0.1"
OLLAMA_PORT = 11434
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_EXPLICIT_PATH: str | None = None
_START_LOCK = threading.Lock()
_STARTED_BY_US = False


def _hidden_startupinfo():
    """StartupInfo that asks Windows not to show any window."""
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return info


def set_explicit_path(path: str | None) -> None:
    """Optional override, e.g. loaded from the settings file."""
    global _EXPLICIT_PATH
    _EXPLICIT_PATH = path or None


def ollama_exe() -> str | None:
    if _EXPLICIT_PATH:
        try:
            if os.path.isfile(_EXPLICIT_PATH):
                return _EXPLICIT_PATH
        except OSError:
            pass
    found = shutil.which("ollama")
    if found:
        return found
    candidates = []
    for base in (
        os.environ.get("LOCALAPPDATA"),
        os.path.join(os.path.expanduser("~"), "AppData", "Local"),
    ):
        if base:
            candidates.append(os.path.join(base, "Programs", "Ollama", "ollama.exe"))
    candidates.append(r"C:\Program Files\Ollama\ollama.exe")
    for path in candidates:
        try:
            if os.path.isfile(path):
                return path
        except OSError:
            continue
    return None


def ollama_app_exe() -> str | None:
    """The tray application, which is a GUI process (never opens a console)."""
    exe = ollama_exe()
    if not exe:
        return None
    candidate = os.path.join(os.path.dirname(exe), "ollama app.exe")
    try:
        if os.path.isfile(candidate):
            return candidate
    except OSError:
        pass
    return None


def is_running(timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((OLLAMA_HOST, OLLAMA_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def start(wait_seconds: float = 30.0) -> tuple[bool, str]:
    """Start Ollama without showing any window and wait until it responds."""
    global _STARTED_BY_US
    with _START_LOCK:
        if is_running():
            return True, "already running"
        exe = ollama_exe()
        if not exe:
            return False, "找不到 ollama.exe"
        # Only ever run the plain `serve` command: the tray application opens
        # its own window, which we must avoid.
        command = [exe, "serve"]
        # CREATE_NO_WINDOW gives the child a hidden console that its own
        # children inherit, so no window ever flashes on screen.
        flags = _NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            startupinfo=_hidden_startupinfo(),
            close_fds=True,
        )
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if is_running():
                _STARTED_BY_US = True
                return True, "started"
            time.sleep(0.4)
        return False, "等待 Ollama 启动超时"


def stop() -> tuple[bool, str]:
    """Stop Ollama (both the tray app and the serve process)."""
    global _STARTED_BY_US
    _STARTED_BY_US = False
    if not is_running(timeout=0.3):
        return True, "not running"
    for image in ("ollama app.exe", "ollama.exe"):
        try:
            subprocess.run(
                ["taskkill", "/IM", image, "/F"],
                capture_output=True,
                creationflags=_NO_WINDOW,
            )
        except Exception:
            pass
    time.sleep(0.6)
    if is_running(timeout=0.6):
        return False, "仍在运行"
    return True, "stopped"


def stop_if_started_here() -> None:
    """Called on program exit: only shut Ollama down if this app started it."""
    if not _STARTED_BY_US:
        return
    try:
        stop()
    except Exception:
        pass
