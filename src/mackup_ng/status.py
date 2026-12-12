"""`mackup status`: what the next sync would do, one line per change.

`sync --dry-run --verbose` answers the same question, but interleaved with
every action block's preview and every skipped file. `status` runs the same
plan — deletions included — against a dry-run sync engine, keeps quiet about
everything already in step, and prints one symbol per group:

    ↑  backed up (this machine has the newer copy)
    ↓  restored (the backup has the newer copy)
    ⇄  both directions (a fanout group, or a directory merge)
    !  a conflict: changed on both sides since the last sync
    ✗  deleted (here or on another machine)
"""

from __future__ import annotations

import contextlib
import io
import os
from collections import Counter
from typing import TYPE_CHECKING

from . import deletions, utils
from .application import ApplicationProfile

if TYPE_CHECKING:
    from .appsdb import ApplicationsDatabase
    from .mackup import Mackup
    from .syncplan import SyncPlan

SYMBOLS: dict[str, tuple[str, str]] = {
    "backup": ("↑", utils.AnsiColor.CYAN),
    "restore": ("↓", utils.AnsiColor.GREEN),
    "both": ("⇄", utils.AnsiColor.BLUE),
    "conflict": ("!", utils.AnsiColor.RED),
    "error": ("E", utils.AnsiColor.RED),
    "delete": ("✗", utils.AnsiColor.YELLOW),
}
LABELS: dict[str, str] = {
    "backup": "to back up",
    "restore": "to restore",
    "both": "to merge",
    "conflict": "conflict(s)",
    "error": "error(s)",
    "delete": "to delete",
}


def classify(stats: dict[str, int]) -> str | None:
    """The one symbol a dry-run group outcome reduces to; None if in step."""
    if stats.get("conflicts"):
        return "conflict"
    if stats.get("errors"):
        return "error"
    backed_up, restored = stats.get("backed_up", 0), stats.get("restored", 0)
    if (backed_up and restored) or stats.get("synchronized"):
        return "both"
    if backed_up:
        return "backup"
    if restored:
        return "restore"
    return None


def _where(dests: list[str]) -> str:
    shown = f"~/{dests[0]}"
    if len(dests) > 1:
        shown += f" (+{len(dests) - 1} more)"
    return shown


def collect(
    mckp: Mackup,
    app_db: ApplicationsDatabase,
    plan: SyncPlan,
) -> list[tuple[str, str, str]]:
    """(kind, path, app name) for every group the next sync would change."""
    changes: list[tuple[str, str, str]] = [
        ("delete", deletions.describe(deletion), "")
        for deletion in plan.deletion_plan
    ]
    # A file the deletions remove is reported as a deletion only: the dry-run
    # engine below runs before them and would otherwise offer to copy it back.
    doomed = {os.path.normpath(deletion.key) for deletion in plan.deletion_plan}
    for source, (dests, globs) in sorted(
        plan.active_groups.items(),
        key=lambda item: (plan.owners[item[0]][0], item[1][0]),
    ):
        if os.path.normpath(source) in doomed:
            continue
        app_name = plan.owners[source][0]
        profile = ApplicationProfile(
            mckp,
            True,
            False,
            globs,
            snapshot=plan.snapshot,
        )
        # The dry-run engine narrates what it would do; status condenses it.
        with contextlib.redirect_stdout(io.StringIO()):
            stats = profile.sync_group(source, dests)
        kind = classify(stats)
        if kind is not None:
            changes.append((kind, _where(dests), app_db.get_name(app_name)))
    return changes


def render(changes: list[tuple[str, str, str]]) -> list[str]:
    """The lines `mackup status` prints."""
    if not changes:
        return ["Everything is in sync."]
    lines: list[str] = []
    for kind, where, app in changes:
        symbol, color = SYMBOLS[kind]
        owner = (
            utils.style_text(f"  ({app})", color=utils.AnsiColor.GRAY) if app else ""
        )
        mark = utils.style_text(symbol, color=color, bold=True)
        lines.append(f"{mark} {where}{owner}")
    counts = Counter(kind for kind, _where_, _app in changes)
    summary = ", ".join(
        f"{counts[kind]} {LABELS[kind]}" for kind in SYMBOLS if counts[kind]
    )
    lines.append("")
    lines.append(summary)
    return lines
