"""Desktop notifications for unattended syncs (`mackup sync --notify`).

A sync started by a timer has nobody watching its output, and the cases that
need a person — a conflict, an error, deletions waiting for a confirmation —
would otherwise go unnoticed. Every failure here is silent: a notification
that cannot be shown must never be what breaks a sync.
"""

from __future__ import annotations

import shutil
import subprocess

from . import hooks

TITLE: str = "mackup-ng"
TIMEOUT: float = 10


def _command(title: str, body: str) -> list[str] | None:
    kind = hooks.os_kind()
    if kind == "macos" and shutil.which("osascript"):
        script = (
            f"display notification {_applescript(body)}"
            f" with title {_applescript(title)}"
        )
        return ["osascript", "-e", script]
    if kind == "android" and shutil.which("termux-notification"):
        return ["termux-notification", "--title", title, "--content", body]
    if shutil.which("notify-send"):
        return ["notify-send", "--app-name", TITLE, title, body]
    return None


def _applescript(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def send(body: str, title: str = TITLE) -> bool:
    """Show one notification; True when a notifier accepted it."""
    command = _command(title, body)
    if command is None:
        return False
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0
