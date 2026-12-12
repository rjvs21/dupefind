"""Activity log: a plain-text record of what dupefind scanned and deleted.

One event per line, newest at the bottom:

    2026-12-09 14:05:42  DELETE    /home/me/a.txt | identical to kept /home/me/b.txt | 4 KB | sha256:9f86d081884c

Logging must never get in the way of the tool, so any problem writing the log
(read-only disk, bad permissions, ...) is silently ignored.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024  # when the log passes this size it is rotated to dupefind.log.1


def log_path() -> Path:
    """Where the log lives. Set DUPEFIND_LOG_FILE to use a different file."""
    override = os.environ.get("DUPEFIND_LOG_FILE")
    if override:
        return Path(override)
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "dupefind-logs"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "dupefind"
    return base / "dupefind.log"


class RunLog:
    """Appends timestamped events to the log file."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else log_path()
        self._fh = None
        self._failed = False

    def _open(self):
        if self._fh is not None or self._failed:
            return self._fh
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if self.path.stat().st_size > MAX_BYTES:
                    os.replace(self.path, self.path.with_name(self.path.name + ".1"))
            except OSError:
                pass  # no file yet, or couldn't rotate: just keep appending
            self._fh = open(self.path, "a", encoding="utf-8", errors="backslashreplace")
        except OSError:
            self._failed = True
        return self._fh

    def write(self, event: str, text: str = "") -> None:
        fh = self._open()
        if fh is None:
            return
        text = text.replace("\r", "\\r").replace("\n", "\\n")  # keep one event per line
        try:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {event:<9} {text}\n")
            fh.flush()
        except (OSError, ValueError):
            self._failed = True

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None


def read_tail(path: Path, count: int) -> tuple:
    """Return (last `count` lines, total number of lines). count 0 means all."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()  # the log is capped at a few MB, so this is cheap
    return (lines if count <= 0 else lines[-count:]), len(lines)
