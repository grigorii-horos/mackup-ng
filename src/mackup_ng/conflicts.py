"""Conflict copies: an edit on two sides is never silently lost.

The sync engine is newest-wins. That is right when only one side changed since
the last sync, and wrong when two did: the older edit would simply be
overwritten. The machine-local snapshot (see :mod:`mackup_ng.deletions`)
already knows what every file looked like after the last sync, so a true
conflict is easy to recognise — the winner and the copy about to be replaced
*both* changed since then, and they still differ.

The newest edit still wins, so a sync never stalls on a question, but the copy
it replaces is first saved under ``.mackup-conflicts/<date>-<host>/`` in the
backup folder, laid out like the trash (``home/<path>`` or
``backup/<path>``), so ``mackup trash`` lists it and ``mackup restore``
brings it back.
"""

from __future__ import annotations

import filecmp
import os
import shutil
import time

from . import deletions

CONFLICTS_DIRNAME: str = ".mackup-conflicts"


def run_dir(backup_root: str, now: float | None = None) -> str:
    """The conflicts folder of one run: a timestamp plus this host's name."""
    now = time.time() if now is None else now
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    return os.path.join(
        backup_root,
        CONFLICTS_DIRNAME,
        f"{stamp}-{deletions.host_name()}",
    )


def snapshot_key(side: str, rel: str) -> str:
    """The snapshot key of one member path (``side`` is backup or home)."""
    return f"{side}:{os.path.normpath(rel)}"


def changed_since(path: str, key: str, snapshot: dict[str, list[int]]) -> bool:
    """True when a regular file differs from what the last sync recorded.

    A file the snapshot does not know is not "changed": with no common
    ancestor there is nothing to have diverged from, and newest-wins is the
    only sensible rule.
    """
    previous = snapshot.get(key)
    if previous is None:
        return False
    current = deletions.fingerprint(path)
    return isinstance(current, list) and current != previous


def is_conflict(
    winner: str,
    winner_key: str,
    loser: str,
    loser_key: str,
    snapshot: dict[str, list[int]],
) -> bool:
    """Whether replacing ``loser`` with ``winner`` would lose an edit."""
    if not (os.path.isfile(winner) and os.path.isfile(loser)):
        return False
    if not changed_since(winner, winner_key, snapshot):
        return False
    if not changed_since(loser, loser_key, snapshot):
        return False
    try:
        return not filecmp.cmp(winner, loser, shallow=False)
    except OSError:
        return False


def save(loser: str, loser_key: str, conflicts_dir: str) -> str:
    """Copy the losing version into the run's conflicts folder; return where."""
    side, _, rel = loser_key.partition(":")
    target = os.path.join(conflicts_dir, side, rel)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy2(loser, target)
    return target
