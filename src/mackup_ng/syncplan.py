"""What a sync will do, resolved before a single file moves.

`sync` and `status` share this: the mapping plan across every selected
config, the fanout groups, which unit owns each group, and the deletions the
snapshot and tombstones imply.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import deletions, ignore, mapping
from .application import ApplicationProfile

if TYPE_CHECKING:
    from .appsdb import ApplicationsDatabase
    from .mackup import Mackup


def build_sync_plan(
    app_db: ApplicationsDatabase,
    apps_to_sync: set[str],
) -> tuple[list[mapping.Pair], list[mapping.Eviction]]:
    """Collect every selected app's pairs in read order and resolve them.

    A config whose top-level ``[when]`` does not hold on this machine declares
    nothing, so it never claims — or evicts — a destination.
    """
    entries = [
        mapping.Pair(
            source=backup,
            dest=local,
            owner_app=app_name,
            owner_slot=slot,
        )
        for app_name in app_db.get_app_order()
        if app_name in apps_to_sync
        and app_db.app_has_sync(app_name)
        and app_db.config_enabled(app_name)
        for local, backup, slot in app_db.get_file_mappings(app_name)
    ]
    return mapping.build_pairs(entries)


@dataclass
class SyncPlan:
    """Everything `sync` (and `status`) decides before a single file moves."""

    pairs: list[mapping.Pair]
    evictions: list[mapping.Eviction]
    groups: dict[str, list[str]]
    orphans: list[str]
    owners: dict[str, tuple[str, int]]
    # (app, slot) -> the groups that unit syncs
    groups_by_slot: dict[tuple[str, int], list[tuple[str, list[str]]]]
    # source -> (dests, ignore globs), for the groups this run really syncs
    active_groups: dict[str, tuple[list[str], ignore.Globs]]
    snapshot: dict[str, list[int]]
    deletion_plan: list[deletions.Deletion] = field(default_factory=list)


def plan_sync(
    mckp: Mackup,
    app_db: ApplicationsDatabase,
    to_backup: set[str],
    *,
    prefer_backup: bool = False,
) -> SyncPlan:
    """Resolve the sync plan and the deletions it implies, changing nothing."""
    pairs, evictions = build_sync_plan(app_db, to_backup)
    groups, orphans = mapping.group_by_source(pairs, evictions)

    # A group is synced in the slot of the config that won its last
    # destination — the config whose declaration actually decided it.
    owners = mapping.group_owners(pairs)
    groups_by_slot: dict[tuple[str, int], list[tuple[str, list[str]]]] = {}
    for source, dests in groups.items():
        groups_by_slot.setdefault(owners[source], []).append((source, dests))

    # Deletions are decided before any file moves, against what this
    # machine saw at its last sync, for exactly the groups this run syncs.
    passing_slots = {
        (app_name, unit.slot)
        for app_name in to_backup
        if app_db.app_has_sync(app_name) and app_db.config_enabled(app_name)
        for unit in app_db.get_units(app_name)
        if unit.passed
    }
    base_globs = ignore.load_globs()
    active_groups = {
        source: (
            dests,
            base_globs + tuple(app_db.get_ignore_patterns(owners[source][0])),
        )
        for source, dests in groups.items()
        if owners[source] in passing_slots
    }
    home = os.environ["HOME"]
    backup_root = mckp.mackup_folder
    tombstones = deletions.legacy_tombstones(
        backup_root,
        groups,
        ApplicationProfile.normalize_relative_path,
    )
    tombstones.update(deletions.load_tombstones(backup_root))
    snapshot = deletions.load_snapshot()
    deletion_plan = [
        deletion
        for source, (dests, globs) in active_groups.items()
        for deletion in deletions.plan_group(
            backup_root,
            home,
            source,
            dests,
            snapshot=snapshot,
            tombstones=tombstones,
            globs=globs,
            prefer_backup=prefer_backup,
        )
    ]
    return SyncPlan(
        pairs=pairs,
        evictions=evictions,
        groups=groups,
        orphans=orphans,
        owners=owners,
        groups_by_slot=groups_by_slot,
        active_groups=active_groups,
        snapshot=snapshot,
        deletion_plan=deletion_plan,
    )
