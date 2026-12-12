"""Which machines share this backup, and which mackup-ng each one runs.

Every sync records this machine in ``.mackup-hosts/<host>.json`` in the
backup folder: its mackup-ng version, OS and the time of its last sync.
`mackup hosts` lists them, and a sync warns about a machine that still runs
an older mackup-ng than this one — an old version on one machine is how a
deletion bug fixed everywhere else can still reach every machine.

A machine that has synced with a version too old to record itself is still
known from its tombstone file; it is listed with an unknown version.
"""

from __future__ import annotations

import json
import os
import time

from . import deletions, hooks, update

HOSTS_DIRNAME: str = ".mackup-hosts"
# A machine that has not synced for this long is taken as retired: it is
# still listed, but no longer warned about.
STALE_AFTER: float = 90 * 24 * 3600
TIME_FORMAT: str = "%Y-%m-%d %H:%M"


def hosts_dir(backup_root: str) -> str:
    """Where every machine keeps its own record."""
    return os.path.join(backup_root, HOSTS_DIRNAME)


def record(backup_root: str, version: str, now: float | None = None) -> None:
    """Write this machine's record. Failing to is no reason to fail a sync."""
    now = time.time() if now is None else now
    path = os.path.join(hosts_dir(backup_root), f"{deletions.host_name()}.json")
    data = {"version": version, "os": hooks.os_kind(), "last_sync": now}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        return


def _json_files(folder: str) -> list[str]:
    try:
        return sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except OSError:
        return []


def load(backup_root: str) -> dict[str, dict]:
    """host -> record; hosts known only from tombstones get an empty record."""
    found: dict[str, dict] = {}
    for name in _json_files(deletions.tombstones_dir(backup_root)):
        found[name[: -len(".json")]] = {}
    folder = hosts_dir(backup_root)
    for name in _json_files(folder):
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        found[name[: -len(".json")]] = data if isinstance(data, dict) else {}
    return found


def is_outdated(data: dict, current: str) -> bool:
    """A recorded machine running an older release than ``current``."""
    return update.is_newer(current, str(data.get("version", "")))


def outdated(
    hosts: dict[str, dict],
    current: str,
    now: float | None = None,
) -> list[tuple[str, str]]:
    """(host, version) of the recently active machines older than ``current``."""
    now = time.time() if now is None else now
    me = deletions.host_name()
    result: list[tuple[str, str]] = []
    for host, data in sorted(hosts.items()):
        if host == me or not data:
            continue
        last = data.get("last_sync")
        if not isinstance(last, (int, float)) or now - last > STALE_AFTER:
            continue
        if is_outdated(data, current):
            result.append((host, str(data.get("version"))))
    return result


def warnings(backup_root: str, current: str) -> list[str]:
    """One line per machine that should be upgraded."""
    return [
        f"Warning: {host} runs mackup-ng {version}, older than this machine's"
        f" {current}; upgrade it there"
        for host, version in outdated(load(backup_root), current)
    ]


def report(backup_root: str, current: str) -> list[str]:
    """The lines `mackup hosts` prints."""
    hosts = load(backup_root)
    if not hosts:
        return ["No machine has recorded itself yet: run `mackup sync`."]
    me = deletions.host_name()
    width = max(len(host) for host in hosts)
    lines: list[str] = []
    for host, data in sorted(hosts.items()):
        version = str(data.get("version") or "unknown (older, does not record)")
        last = data.get("last_sync")
        when = (
            time.strftime(TIME_FORMAT, time.localtime(last))
            if isinstance(last, (int, float))
            else "-"
        )
        notes = []
        if host == me:
            notes.append("this machine")
        if data.get("os"):
            notes.append(str(data["os"]))
        if data and is_outdated(data, current):
            notes.append("outdated")
        suffix = f"  ({', '.join(notes)})" if notes else ""
        lines.append(f"{host:<{width}}  {when:<16}  {version}{suffix}")
    return lines
