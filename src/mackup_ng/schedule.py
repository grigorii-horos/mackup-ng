"""`mackup schedule`: run `mackup sync --notify` on a timer.

Linux gets a systemd user timer, macOS a launchd agent. Both run the same
command a person would, non-interactively: every question a sync could ask
(large or risky deletions) is answered "no" for lack of a terminal, so an
unattended sync stops rather than deletes, and `--notify` says so.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass

from . import dirs, hooks

UNIT: str = "mackup-sync"
LABEL: str = "io.github.grigorii-horos.mackup-ng.sync"
DEFAULT_MINUTES: int = 60
TIMEOUT: float = 30


class ScheduleError(Exception):
    """The schedule could not be changed; the message says why."""


@dataclass(frozen=True)
class Plan:
    """The files a schedule consists of, and the commands that activate it."""

    files: dict[str, str]  # path -> content
    enable: list[list[str]]
    disable: list[list[str]]
    status: list[str]


def mackup_command() -> str:
    """The absolute path of the installed mackup-ng executable."""
    for name in ("mackup-ng", "mackup"):
        found = shutil.which(name)
        if found:
            return os.path.abspath(found)
    argv0 = os.path.abspath(sys.argv[0])
    if os.path.isfile(argv0) and os.access(argv0, os.X_OK):
        return argv0
    raise ScheduleError(
        "cannot find the mackup-ng executable on PATH; install it as a tool"
        " (uv tool install mackup-ng) first",
    )


def _quote_systemd(arg: str) -> str:
    if arg and all(c.isalnum() or c in "/._-+=:@" for c in arg):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def systemd_plan(executable: str, minutes: int) -> Plan:
    """A systemd user service + timer pair."""
    folder = os.path.join(dirs.user_config_home(), "systemd", "user")
    service = os.path.join(folder, f"{UNIT}.service")
    timer = os.path.join(folder, f"{UNIT}.timer")
    exec_start = " ".join(_quote_systemd(a) for a in (executable, "sync", "--notify"))
    files = {
        service: (
            "[Unit]\n"
            "Description=mackup-ng: sync application settings\n"
            "After=network-online.target\n"
            "\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart={exec_start}\n"
            "Nice=10\n"
            "IOSchedulingClass=idle\n"
        ),
        timer: (
            "[Unit]\n"
            "Description=mackup-ng: sync application settings periodically\n"
            "\n"
            "[Timer]\n"
            "OnBootSec=5min\n"
            f"OnUnitActiveSec={minutes}min\n"
            "RandomizedDelaySec=2min\n"
            "\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        ),
    }
    ctl = ["systemctl", "--user"]
    return Plan(
        files=files,
        enable=[[*ctl, "daemon-reload"], [*ctl, "enable", "--now", f"{UNIT}.timer"]],
        disable=[[*ctl, "disable", "--now", f"{UNIT}.timer"], [*ctl, "daemon-reload"]],
        status=[*ctl, "list-timers", f"{UNIT}.timer", "--all", "--no-pager"],
    )


def _xml(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def launchd_plan(executable: str, minutes: int) -> Plan:
    """A launchd agent in ~/Library/LaunchAgents."""
    home = os.environ["HOME"]
    path = os.path.join(home, "Library", "LaunchAgents", f"{LABEL}.plist")
    log = os.path.join(dirs.state_dir(), "schedule.log")
    args = "".join(
        f"        <string>{_xml(a)}</string>\n"
        for a in (executable, "sync", "--notify")
    )
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"'
        ' "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"    <key>Label</key>\n    <string>{LABEL}</string>\n"
        f"    <key>ProgramArguments</key>\n    <array>\n{args}    </array>\n"
        f"    <key>StartInterval</key>\n    <integer>{minutes * 60}</integer>\n"
        "    <key>RunAtLoad</key>\n    <true/>\n"
        "    <key>ProcessType</key>\n    <string>Background</string>\n"
        f"    <key>StandardOutPath</key>\n    <string>{_xml(log)}</string>\n"
        f"    <key>StandardErrorPath</key>\n    <string>{_xml(log)}</string>\n"
        "</dict>\n"
        "</plist>\n"
    )
    domain = f"gui/{os.getuid()}"
    return Plan(
        files={path: content},
        enable=[["launchctl", "bootstrap", domain, path]],
        disable=[["launchctl", "bootout", f"{domain}/{LABEL}"]],
        status=["launchctl", "print", f"{domain}/{LABEL}"],
    )


def plan_for_this_machine(minutes: int = DEFAULT_MINUTES) -> Plan:
    """The schedule for this OS; ScheduleError where there is none."""
    if minutes < 1:
        raise ScheduleError("--every must be at least 1 minute")
    kind = hooks.os_kind()
    if kind == "linux":
        if not shutil.which("systemctl"):
            raise ScheduleError("systemctl not found: no systemd user session")
        return systemd_plan(mackup_command(), minutes)
    if kind == "macos":
        return launchd_plan(mackup_command(), minutes)
    raise ScheduleError(
        f"scheduling is not supported on {kind}; run `mackup sync` from cron"
        " or a task scheduler instead",
    )


def _run(command: list[str], *, check: bool = True) -> str:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ScheduleError(f"{' '.join(command)}: {exc}") from exc
    if check and result.returncode != 0:
        output = (result.stderr or result.stdout).strip()
        raise ScheduleError(f"{' '.join(command)} failed: {output}")
    return (result.stdout + result.stderr).strip()


def enable(plan: Plan, dry_run: bool = False) -> list[str]:
    """Write the files and activate them; return what was done."""
    done: list[str] = []
    for path, content in plan.files.items():
        done.append(f"{'Would write' if dry_run else 'Wrote'} {path}")
        if dry_run:
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
    if plan.enable[0][0] == "launchctl" and not dry_run:
        # Re-enabling: unload the previous definition first, or bootstrap fails.
        _run(plan.disable[0], check=False)
    for command in plan.enable:
        done.append(f"{'Would run' if dry_run else 'Ran'} {' '.join(command)}")
        if not dry_run:
            _run(command)
    return done


def disable(plan: Plan, dry_run: bool = False) -> list[str]:
    """Deactivate and remove the files; return what was done."""
    present = [path for path in plan.files if os.path.exists(path)]
    if not present:
        return ["No schedule is installed."]
    verb = "Would run" if dry_run else "Ran"
    stop, *after = plan.disable
    done = [f"{verb} {' '.join(stop)}"]
    if not dry_run:
        _run(stop, check=False)
    for path in present:
        done.append(f"{'Would remove' if dry_run else 'Removed'} {path}")
        if not dry_run:
            os.remove(path)
    for command in after:
        done.append(f"{verb} {' '.join(command)}")
        if not dry_run:
            _run(command, check=False)
    return done


def status(plan: Plan) -> list[str]:
    """Whether a schedule is installed, and the scheduler's own view of it."""
    present = [path for path in plan.files if os.path.exists(path)]
    if not present:
        return ["No schedule is installed. Enable one with: mackup schedule enable"]
    lines = [f"Installed: {path}" for path in present]
    lines.append(_run(plan.status, check=False))
    return lines
