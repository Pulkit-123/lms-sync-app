"""The problem log (data/problems.log): what the app was asked to do around the
fragile steps and what went wrong, kept so a student can copy it from the page
and send it on. Never holds the login token or the account's home path."""
from __future__ import annotations

import platform
import re
import sys
import threading
import time
from pathlib import Path

import desktop
import state

LOG_PATH = state.DATA_DIR / "problems.log"
MAX_BYTES = 200_000
REPORT_LINES = 150
# On Windows two appends at the same moment overwrite each other, so one writer at a time:
_writing = threading.Lock()  # between this app's threads, and the file lock between processes


def redact(text: str, home: str | None = None) -> str:
    """Hide login tokens and the account name inside folder paths (pure apart from the default home)."""
    text = re.sub(r"((?:ws)?token[=:]\s*|MOODLE_WSTOKEN=)[^&\s'\"]+", r"\1***", text, flags=re.IGNORECASE)
    home = home if home is not None else str(Path.home())
    if len(home) > 3:
        for form in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:
            text = re.sub(re.escape(form), "~", text, flags=re.IGNORECASE)
    return text


def record(message: str) -> None:
    """Add one entry. Logging must never be the thing that breaks the app."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {redact(message)}\n"
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _writing, desktop.file_lock(LOG_PATH.with_suffix(".lock")):
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_BYTES:
                LOG_PATH.write_bytes(LOG_PATH.read_bytes()[-MAX_BYTES // 2:])
            with open(LOG_PATH, "a", encoding="utf-8", errors="backslashreplace") as f:
                f.write(line)
    except OSError as e:
        print(f"  x couldn't write the problem log: {e}", file=sys.stderr)


def report(version: str, browser: str = "") -> str:
    """Everything worth sending when something doesn't work."""
    try:
        lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-REPORT_LINES:]
    except FileNotFoundError:
        lines = []
    head = [
        f"LMS Sync {version} — problem report, {time.strftime('%Y-%m-%d %H:%M')}",
        f"Computer: {platform.platform()} · Python {platform.python_version()}",
        f"Browser: {browser[:200]}",
        "",
    ]
    return redact("\n".join(head + (lines or ["(nothing has been logged yet)"])))
