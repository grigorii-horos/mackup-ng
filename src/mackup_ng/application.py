"""
Application Profile.

An Application Profile contains all the information about an application in
Mackup. Name, files, ...
"""

import filecmp
import math
import os
from collections.abc import Callable

from . import conflicts, ignore, utils
from .mackup import Mackup


class ApplicationProfile:
    """Instantiate this class with application specific data."""

    def __init__(  # noqa: PLR0913
        self,
        mackup: Mackup,
        dry_run: bool,
        verbose: bool,
        ignore_globs: ignore.Globs = (),
        prefer_backup: bool = False,
        *,
        snapshot: dict[str, list[int]] | None = None,
        conflicts_dir: str | None = None,
    ) -> None:
        """Create an ApplicationProfile bound to a Mackup storage folder.

        The sync engine works on the groups handed to :meth:`sync_group`, so
        the profile itself carries no file list. ``ignore_globs`` are the names
        this profile must leave alone in both directions: the global ignore
        files plus whatever the config being synced adds.

        ``prefer_backup`` gives the backup side authority over every contest,
        whatever the timestamps say. ``mackup init`` needs it: on a fresh
        machine the applications you just installed have written their default
        configs with today's timestamp, so the ordinary newest-wins rule would
        let those defaults beat the real settings in the backup — and then
        propagate them to every other machine on the next sync.

        ``snapshot`` is what this machine saw at its last sync (see
        :mod:`mackup_ng.deletions`). With it, a copy that is about to be
        replaced although it changed since then too is a conflict: it is
        saved under ``conflicts_dir`` before being overwritten. Without it,
        conflicts are not detected.
        """
        assert isinstance(mackup, Mackup)
        self.mackup: Mackup = mackup
        self.dry_run: bool = dry_run
        self.verbose: bool = verbose
        self.ignore_globs: ignore.Globs = tuple(ignore_globs)
        self.prefer_backup: bool = prefer_backup
        # Trailing separator so a sibling folder whose name merely starts with
        # the backup folder's name is not mistaken for a path inside it.
        self.backup_root: str = os.path.join(mackup.mackup_folder, "")
        self.snapshot: dict[str, list[int]] | None = snapshot
        self.conflicts_dir: str = conflicts_dir or conflicts.run_dir(
            mackup.mackup_folder,
        )

    def effective_mtime(self, path: str) -> float:
        """This profile's :meth:`get_effective_mtime`, ignores applied.

        Under ``prefer_backup`` a path inside the backup folder reports an
        infinite mtime. Every contest in this engine — newest member wins, and
        the "not older than the winner" skip that follows it — resolves through
        this one comparison, so making the backup unbeatable here makes it
        unbeatable everywhere, with no second rule to keep in step. A path the
        backup does not hold is simply not a candidate, so the local side still
        reaches the backup on its own.
        """
        if self.prefer_backup and path.startswith(self.backup_root):
            return math.inf
        return self.get_effective_mtime(path, self.ignore_globs)

    def copytree_ignore(self) -> Callable[[str, list[str]], set[str]]:
        """This profile's ignore callable for whole-folder copies."""
        return ignore.copytree_ignore(self.ignore_globs)

    @staticmethod
    def _print(message: str) -> None:
        """Print a user-facing message with terminal color highlighting."""
        print(utils.colorize_message(message))

    def member_paths(self, source: str, dests: list[str]) -> list[str]:
        """Absolute paths of a fanout group: the backup source, then dests."""
        return [
            os.path.join(self.mackup.mackup_folder, source),
            *(os.path.join(os.environ["HOME"], dest) for dest in dests),
        ]

    @staticmethod
    def new_stats() -> dict[str, int]:
        """A zeroed statistics dict with every key the reporter expects."""
        return {
            "backed_up": 0,
            "restored": 0,
            "synchronized": 0,
            "deleted": 0,
            "skipped": 0,
            "errors": 0,
            "conflicts": 0,
        }

    def same_content(self, winner: str, member: str) -> bool:
        """True when two regular files hold the same bytes.

        Then nothing needs copying: only the older modification time is moved
        up to the winner's (not on a dry run), so the pair stops looking out
        of step without a byte being rewritten — and `status` stays quiet
        about files whose timestamps alone differ.
        """
        if not (os.path.isfile(winner) and os.path.isfile(member)):
            return False
        try:
            if not filecmp.cmp(winner, member, shallow=False):
                return False
            if not self.dry_run:
                stat = os.stat(winner)
                os.utime(member, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        except OSError:
            return False
        if self.verbose:
            self._print(f"Skipping {member}\n  same content as\n  {winner}")
        return True

    @staticmethod
    def member_keys(source: str, dests: list[str]) -> list[str]:
        """Snapshot keys of a group's members, parallel to member_paths()."""
        return [
            conflicts.snapshot_key("backup", source),
            *(conflicts.snapshot_key("home", dest) for dest in dests),
        ]

    def guard_conflict(
        self,
        winner: str,
        winner_key: str | None,
        loser: str,
        loser_key: str | None,
        stats: dict[str, int],
    ) -> bool:
        """Save ``loser`` first if overwriting it would lose an edit.

        Returns False when the loser must be left alone: it is a conflict and
        its copy could not be saved, so overwriting it would destroy the only
        copy of that edit.
        """
        if self.snapshot is None or winner_key is None or loser_key is None:
            return True
        if not conflicts.is_conflict(
            winner,
            winner_key,
            loser,
            loser_key,
            self.snapshot,
        ):
            return True
        stats["conflicts"] += 1
        if self.dry_run:
            self._print(
                f"Warning: conflict: {loser} changed on both sides; the newer"
                " copy would win and this one would be kept as a conflict copy",
            )
            return True
        try:
            saved = conflicts.save(loser, loser_key, self.conflicts_dir)
        except OSError as e:
            self._print(
                f"Error: conflict: unable to save {loser} before replacing it,"
                f" left it alone: {e}",
            )
            stats["errors"] += 1
            return False
        self._print(
            f"Warning: conflict: {loser} changed on both sides; kept the newer"
            f" copy, saved this one to {saved}",
        )
        return True

    def sync_group(self, source: str, dests: list[str]) -> dict[str, int]:
        """Sync one fanout group: newest member wins and reaches every other.

        Members are peers — the backup side has no special authority. A group
        of two members is the ordinary 1:1 case.
        """
        stats = self.new_stats()
        members = self.member_paths(source, dests)
        keys = self.member_keys(source, dests)
        backup_path = members[0]
        existing = self.existing_members(members)
        if not existing:
            return stats

        if len({os.path.isdir(path) for path in existing}) > 1:
            # Members disagree on file vs. directory. Resolve the clash first:
            # the newest member replaces every member of the other type, the
            # way the pairwise engine did. Otherwise a directory merge would
            # try to makedirs() over a regular file and blow up the whole run.
            for key, value in self.replace_clashing_members(
                existing,
                backup_path,
            ).items():
                stats[key] += value
            existing = self.existing_members(members)
            if not existing or len({os.path.isdir(p) for p in existing}) > 1:
                # Dry run (nothing was written) or a failed replacement.
                return stats

        if any(os.path.isdir(path) for path in existing):
            for key, value in self.sync_members_directory(members, keys).items():
                stats[key] += value
            return stats

        for key, value in self.sync_members_file(
            members,
            backup_path,
            keys,
        ).items():
            stats[key] += value
        return stats

    @staticmethod
    def existing_members(members: list[str]) -> list[str]:
        """The members that currently exist as a regular file or a directory."""
        return [path for path in members if os.path.isfile(path) or os.path.isdir(path)]

    def replace_clashing_members(
        self,
        existing: list[str],
        backup_path: str,
    ) -> dict[str, int]:
        """Replace members whose type differs from the newest member's.

        The newest member wins wholesale: a loser of the other type is deleted
        and replaced by a copy of the winner. Members of the winner's type are
        left to the normal entry-by-entry sync.
        """
        stats = self.new_stats()
        winner = max(existing, key=self.effective_mtime)
        winner_is_dir = os.path.isdir(winner)

        for member in existing:
            if member == winner or os.path.isdir(member) == winner_is_dir:
                continue
            if self.verbose:
                self._print(
                    f"Replacing\n  {member}\n  with\n  {winner}\n"
                    "  (file/directory type conflict)",
                )
            if not self.dry_run:
                try:
                    utils.delete(member)
                    utils.copy(winner, member, self.copytree_ignore())
                except OSError as e:
                    self._print(
                        f"Error: Unable to replace {member} with {winner}: {e}",
                    )
                    stats["errors"] += 1
                    continue
            if member == backup_path:
                stats["backed_up"] += 1
            else:
                stats["restored"] += 1
        return stats

    def sync_members_file(
        self,
        members: list[str],
        backup_path: str,
        keys: list[str] | None = None,
    ) -> dict[str, int]:
        """Sync a group whose members are all regular files."""
        stats = self.new_stats()
        key_of = dict(zip(members, keys, strict=True)) if keys else {}
        existing = self.existing_members(members)
        if not existing:
            return stats

        winner = max(existing, key=self.effective_mtime)
        winner_mtime = self.effective_mtime(winner)

        for member in members:
            if member == winner:
                continue
            if os.path.exists(member):
                if os.path.samefile(member, winner):
                    if self.verbose:
                        self._print(
                            f"Skipping {member}\n  already linked to\n  {winner}",
                        )
                    stats["skipped"] += 1
                    continue
                if self.effective_mtime(member) >= winner_mtime:
                    if self.verbose:
                        self._print(
                            f"Skipping {member}\n  not older than\n  {winner}",
                        )
                    stats["skipped"] += 1
                    continue
                if self.same_content(winner, member):
                    stats["skipped"] += 1
                    continue
                if not self.guard_conflict(
                    winner,
                    key_of.get(winner),
                    member,
                    key_of.get(member),
                    stats,
                ):
                    continue

            if self.verbose:
                self._print(f"Copying\n  {winner}\n  to\n  {member} ...")

            if not self.dry_run:
                try:
                    if os.path.lexists(member):
                        utils.delete(member)
                    utils.copy(winner, member, self.copytree_ignore())
                except OSError as e:
                    # Any OSError disqualifies just this member: no permission,
                    # but also a plain file where a parent directory belongs.
                    self._print(
                        f"Error: Unable to copy file from {winner} to {member}: {e}",
                    )
                    stats["errors"] += 1
                    continue

            if member == backup_path:
                stats["backed_up"] += 1
            else:
                stats["restored"] += 1

        return stats

    def sync_members_directory(
        self,
        members: list[str],
        keys: list[str] | None = None,
    ) -> dict[str, int]:
        """Merge N directory members entry by entry; newest entry wins.

        Every member ends up holding the union of the group's entries. A
        member that does not exist yet is created, so a backup directory can
        fan out to fresh destinations.
        """
        stats = self.new_stats()
        present = [path for path in members if os.path.isdir(path)]
        if not present:
            return stats

        root_source = max(present, key=os.path.getmtime)
        failed_members: set[str] = set()
        if not self.dry_run:
            for member in members:
                try:
                    self.ensure_directory(member, root_source)
                except OSError as e:
                    # Any OSError (no permission, but also a plain file where
                    # the directory should go) disqualifies just this member.
                    self._print(
                        f"Error: Unable to create directory {member}: {e}",
                    )
                    stats["errors"] += 1
                    failed_members.add(member)

        entries: list[str] = []
        for member in present:
            for entry in sorted(
                self.collect_relative_entries(member, self.ignore_globs),
            ):
                if entry not in entries:
                    entries.append(entry)

        changed = False
        for entry in entries:
            targets = [os.path.join(member, entry) for member in members]
            holders = [path for path in targets if os.path.exists(path)]
            if not holders:
                continue
            winner = max(holders, key=self.effective_mtime)
            winner_mtime = self.effective_mtime(winner)
            winner_is_dir = os.path.isdir(winner)

            target_keys: list[str | None] = (
                [os.path.join(key, entry) for key in keys] if keys else
                [None] * len(members)
            )
            winner_key = target_keys[targets.index(winner)]
            for target, member, target_key in zip(
                targets,
                members,
                target_keys,
                strict=True,
            ):
                if target == winner:
                    continue
                if member in failed_members:
                    continue
                # A directory entry carries no content of its own — its files
                # are entries too — so one that exists on both sides is in
                # step whatever its mtime says. That mtime moves on its own
                # whenever a file inside is written, so comparing it made
                # every synced directory look changed again on the next run.
                if (
                    os.path.exists(target)
                    and os.path.isdir(target) == winner_is_dir
                    and (winner_is_dir or self.effective_mtime(target) >= winner_mtime)
                ):
                    continue
                if not winner_is_dir and self.same_content(winner, target):
                    continue
                if not winner_is_dir and not self.guard_conflict(
                    winner,
                    winner_key,
                    target,
                    target_key,
                    stats,
                ):
                    continue
                if self.dry_run:
                    changed = True
                    continue
                try:
                    if winner_is_dir:
                        if os.path.lexists(target) and not os.path.isdir(target):
                            utils.delete(target)
                        self.ensure_directory(target, winner)
                    else:
                        if self.verbose:
                            self._print(f"Copying {entry} to {target}")
                        self.copy_item(winner, target)
                except OSError as e:
                    self._print(
                        f"Error: Unable to copy {winner} to {target}: {e}",
                    )
                    stats["errors"] += 1
                    continue
                changed = True

        if changed:
            stats["synchronized"] += 1
        else:
            stats["skipped"] += 1
        return stats

    @staticmethod
    def normalize_relative_path(path: str) -> str:
        """Normalize a user/log path to a relative Mackup config path."""
        normalized = os.path.normpath(os.path.expanduser(path))
        home = os.path.abspath(os.environ["HOME"])
        if os.path.isabs(normalized):
            normalized_abs = os.path.abspath(normalized)
            try:
                normalized = os.path.relpath(normalized_abs, home)
            except ValueError:
                normalized = normalized_abs
        while normalized.startswith(f".{os.sep}"):
            normalized = normalized[2:]
        return normalized

    @staticmethod
    def get_effective_mtime(path: str, globs: ignore.Globs = ()) -> float:
        """
        Return comparable mtime for a file or directory.

        For directories, the newest mtime in the whole tree is used so changes
        to nested files/folders are considered during sync. Ignored entries are
        left out: a conflict copy Syncthing wrote a second ago would otherwise
        make its whole side look newer than a real edit on the other machine.
        """
        latest_mtime = os.path.getmtime(path)

        if os.path.isdir(path):
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if not ignore.is_ignored(globs, d)]
                for name in dirs + files:
                    if ignore.is_ignored(globs, name):
                        continue
                    entry_mtime = os.path.getmtime(os.path.join(root, name))
                    latest_mtime = max(latest_mtime, entry_mtime)

        return latest_mtime

    @staticmethod
    def collect_relative_entries(root: str, globs: ignore.Globs = ()) -> set[str]:
        """Collect all file and directory entries under root (relative paths).

        Ignored names are left out, and ignored directories are not descended
        into, so nothing below them can be carried anywhere either.
        """
        entries: set[str] = set()
        for cur_root, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not ignore.is_ignored(globs, d)]
            for name in dirs + files:
                if ignore.is_ignored(globs, name):
                    continue
                entries.add(os.path.relpath(os.path.join(cur_root, name), root))
        return entries

    def copy_item(self, source: str, destination: str) -> None:
        """
        Copy source item to destination, replacing destination when types differ.
        """
        if os.path.lexists(destination):
            source_is_dir = os.path.isdir(source)
            destination_is_dir = os.path.isdir(destination)
            if source_is_dir != destination_is_dir:
                utils.delete(destination)
        utils.copy(source, destination, self.copytree_ignore())

    @staticmethod
    def ensure_directory(path: str, mode_from: str) -> None:
        """Ensure directory exists and mirror mtime from mode_from."""
        os.makedirs(path, exist_ok=True)
        dir_mtime = os.path.getmtime(mode_from)
        os.utime(path, (dir_mtime, dir_mtime))
