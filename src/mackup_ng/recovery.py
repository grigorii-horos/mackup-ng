"""`mackup trash` and `mackup restore`: get back what a sync replaced.

Nothing a sync removes is unlinked outright. Deleted files go to
``.mackup-trash/<date>-<host>/``, and the losing side of a conflict to
``.mackup-conflicts/<date>-<host>/``, both inside the backup folder and both
laid out as ``home/<path>`` / ``backup/<path>``. This module lists those runs
and moves a file back.

A restored file gets a fresh modification time: restoring is an edit, and it
must win the next sync, against the backup copy as well as against a
tombstone left by the deletion.
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass

from . import conflicts, deletions, utils

KINDS: tuple[tuple[str, str], ...] = (
    ("trash", deletions.TRASH_DIRNAME),
    ("conflict", conflicts.CONFLICTS_DIRNAME),
)


@dataclass(frozen=True)
class Run:
    """One sync's worth of trash or conflict copies."""

    kind: str  # "trash" or "conflict"
    name: str  # <date>-<host>
    path: str
    files: tuple[str, ...]  # relative to path, e.g. "home/.bashrc"


def _files_under(root: str) -> tuple[str, ...]:
    found: list[str] = []
    for cur, _subdirs, names in os.walk(root):
        found.extend(os.path.relpath(os.path.join(cur, n), root) for n in names)
    return tuple(sorted(found))


def list_runs(backup_root: str) -> list[Run]:
    """Every trash and conflict run, newest first."""
    runs: list[Run] = []
    for kind, dirname in KINDS:
        folder = os.path.join(backup_root, dirname)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            if os.path.isdir(path):
                runs.append(Run(kind, name, path, _files_under(path)))
    runs.sort(key=lambda run: (run.name, run.kind), reverse=True)
    return runs


def run_time(run: Run) -> float | None:
    """When a run was written, from its ``<YYYYmmdd-HHMMSS>-<host>`` name."""
    try:
        return time.mktime(time.strptime(run.name[:15], "%Y%m%d-%H%M%S"))
    except ValueError:
        return None


def expired(runs: list[Run], days: float, now: float | None = None) -> list[Run]:
    """The runs older than ``days``; a run with an unreadable name never is."""
    now = time.time() if now is None else now
    cutoff = now - days * 24 * 3600
    return [
        run
        for run in runs
        if (stamp := run_time(run)) is not None and stamp < cutoff
    ]


def purge(runs: list[Run], dry_run: bool = False) -> int:
    """Delete whole runs for good; return how many files went with them."""
    removed = 0
    for run in runs:
        if not dry_run:
            shutil.rmtree(run.path, ignore_errors=True)
        removed += len(run.files)
    return removed


def report(runs: list[Run], verbose: bool) -> list[str]:
    """Lines for `mackup trash`."""
    if not runs:
        return ["The trash is empty: no sync has deleted or replaced anything."]
    lines: list[str] = []
    for run in runs:
        label = "deleted" if run.kind == "trash" else "conflict copies"
        lines.append(f"{run.name}  {len(run.files)} file(s), {label}")
        if verbose:
            lines.extend(f"  {_display(rel)}" for rel in run.files)
    lines.append("")
    lines.append("Bring one back with: mackup restore <path>")
    return lines


def _display(rel: str) -> str:
    side, _, path = rel.partition(os.sep)
    return f"~/{path}" if side == deletions.HOME else f"<backup>/{path}"


@dataclass(frozen=True)
class Found:
    """One saved version of a requested path."""

    run: Run
    side: str  # home or backup
    rel: str  # the requested path, relative to its side's root
    files: tuple[str, ...]  # files of the run that belong to it


def find(runs: list[Run], rel: str) -> Found | None:
    """The newest saved version of ``rel`` (a file or a directory).

    A home-side copy is preferred over a backup-side one of the same run:
    the path is one the user knows from their own home directory.
    """
    rel = os.path.normpath(rel)
    for run in runs:
        for side in (deletions.HOME, deletions.BACKUP):
            prefix = os.path.join(side, rel)
            files = tuple(
                f for f in run.files if f == prefix or f.startswith(prefix + os.sep)
            )
            if files:
                return Found(run, side, rel, files)
    return None


def restore(
    found: Found,
    backup_root: str,
    home: str,
    *,
    dry_run: bool = False,
    now: float | None = None,
) -> tuple[int, list[str]]:
    """Move a saved version back into place; return (restored count, lines).

    A file already sitting at the target is not overwritten: it is moved to
    the trash first, so a restore can itself be undone.
    """
    now = time.time() if now is None else now
    base = home if found.side == deletions.HOME else backup_root
    displaced_dir = deletions.trash_run_dir(backup_root, now)
    restored = 0
    lines: list[str] = []
    for rel_file in found.files:
        _side, _, path = rel_file.partition(os.sep)
        source = os.path.join(found.run.path, rel_file)
        target = os.path.join(base, path)
        if dry_run:
            lines.append(f"Would restore {target}")
            restored += 1
            continue
        try:
            if os.path.lexists(target):
                if os.path.isdir(target) and not os.path.islink(target):
                    lines.append(
                        f"Error: {target} is a directory, not restoring over it",
                    )
                    continue
                parked = os.path.join(displaced_dir, found.side, path)
                os.makedirs(os.path.dirname(parked), exist_ok=True)
                shutil.move(target, parked)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(source, target)
            os.utime(target, None)
        except OSError as exc:
            lines.append(f"Error: unable to restore {target}: {exc}")
            continue
        _prune_empty(os.path.dirname(source), found.run.path)
        restored += 1
        lines.append(f"Restored {target}")
    if not dry_run:
        _prune_empty(found.run.path, os.path.dirname(found.run.path))
    return restored, lines


def _prune_empty(directory: str, stop: str) -> None:
    """Remove empty directories from ``directory`` up to, not including, stop."""
    stop = os.path.abspath(stop)
    current = os.path.abspath(directory)
    while current != stop and current.startswith(stop + os.sep):
        try:
            os.rmdir(current)
        except OSError:
            return
        current = os.path.dirname(current)


def relative_request(path: str, home: str, backup_root: str) -> str:
    """The path the user asked for, relative to $HOME or the backup folder."""
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        # Like `mackup info`: a relative path is relative to $HOME.
        return os.path.normpath(expanded)
    absolute = os.path.abspath(expanded)
    for base in (backup_root, home):
        root = os.path.abspath(base)
        if absolute.startswith(root + os.sep):
            return os.path.relpath(absolute, root)
    utils.error(f"{path} is neither in your home directory nor in the backup")
