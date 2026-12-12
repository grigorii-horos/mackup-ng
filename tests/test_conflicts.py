"""Conflicts: an edit on both sides since the last sync is never lost."""

import os
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from mackup_ng import conflicts, deletions
from mackup_ng.application import ApplicationProfile
from mackup_ng.mackup import Mackup

OLD = 1_000_000_000


def write(path: str, content: str, mtime: float) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(content)
    os.utime(path, (mtime, mtime))


def read(path: str) -> str:
    with open(path) as handle:
        return handle.read()


class Machine:
    def __init__(self, backup: str) -> None:
        self.home = tempfile.mkdtemp(prefix="mackup_conf_home_")
        self.backup = backup
        self.snapshot: dict = {}
        self.conflicts_dir = os.path.join(backup, conflicts.CONFLICTS_DIRNAME, "run")

    def sync(self, source, dests, dry_run=False):
        mackup = Mock(spec=Mackup)
        mackup.mackup_folder = self.backup
        with patch.dict(os.environ, {"HOME": self.home}):
            stats = ApplicationProfile(
                mackup,
                dry_run,
                False,
                snapshot=self.snapshot,
                conflicts_dir=self.conflicts_dir,
            ).sync_group(source, dests)
        if not dry_run:
            deletions.refresh_snapshot(
                self.snapshot, self.backup, self.home, source, dests,
            )
        return stats


class ConflictTestCase(unittest.TestCase):
    def setUp(self):
        self.backup = tempfile.mkdtemp(prefix="mackup_conf_backup_")
        self.a = Machine(self.backup)
        self.b = Machine(self.backup)
        for path in (self.backup, self.a.home, self.b.home):
            self.addCleanup(shutil.rmtree, path, True)

    def saved(self, machine, *parts):
        return os.path.join(machine.conflicts_dir, *parts)

    def test_file_edited_on_two_machines_keeps_both(self):
        write(os.path.join(self.a.home, ".rc"), "base", OLD)
        self.a.sync(".rc", [".rc"])
        self.b.sync(".rc", [".rc"])
        # A edits and syncs; B edits too (older) before seeing A's edit.
        write(os.path.join(self.a.home, ".rc"), "from A", OLD + 200)
        write(os.path.join(self.b.home, ".rc"), "from B", OLD + 100)
        self.a.sync(".rc", [".rc"])

        stats = self.b.sync(".rc", [".rc"])

        assert stats["conflicts"] == 1
        assert read(os.path.join(self.b.home, ".rc")) == "from A"
        assert read(self.saved(self.b, "home", ".rc")) == "from B"

    def test_one_sided_edit_is_not_a_conflict(self):
        write(os.path.join(self.a.home, ".rc"), "base", OLD)
        self.a.sync(".rc", [".rc"])
        self.b.sync(".rc", [".rc"])
        write(os.path.join(self.a.home, ".rc"), "from A", OLD + 200)
        self.a.sync(".rc", [".rc"])

        stats = self.b.sync(".rc", [".rc"])

        assert stats["conflicts"] == 0
        assert read(os.path.join(self.b.home, ".rc")) == "from A"
        assert not os.path.exists(self.b.conflicts_dir)

    def test_same_edit_on_both_sides_is_not_a_conflict(self):
        write(os.path.join(self.a.home, ".rc"), "base", OLD)
        self.a.sync(".rc", [".rc"])
        self.b.sync(".rc", [".rc"])
        write(os.path.join(self.a.home, ".rc"), "same", OLD + 200)
        write(os.path.join(self.b.home, ".rc"), "same", OLD + 100)
        self.a.sync(".rc", [".rc"])

        assert self.b.sync(".rc", [".rc"])["conflicts"] == 0

    def test_newer_local_edit_saves_the_backup_side(self):
        write(os.path.join(self.a.home, ".rc"), "base", OLD)
        self.a.sync(".rc", [".rc"])
        self.b.sync(".rc", [".rc"])
        write(os.path.join(self.a.home, ".rc"), "from A", OLD + 100)
        self.a.sync(".rc", [".rc"])
        write(os.path.join(self.b.home, ".rc"), "from B", OLD + 200)

        stats = self.b.sync(".rc", [".rc"])

        assert stats["conflicts"] == 1
        assert read(os.path.join(self.backup, ".rc")) == "from B"
        assert read(self.saved(self.b, "backup", ".rc")) == "from A"

    def test_directory_entries_conflict_per_file(self):
        write(os.path.join(self.a.home, ".app", "x.conf"), "base", OLD)
        write(os.path.join(self.a.home, ".app", "y.conf"), "base", OLD)
        self.a.sync(".app", [".app"])
        self.b.sync(".app", [".app"])
        write(os.path.join(self.a.home, ".app", "x.conf"), "from A", OLD + 200)
        write(os.path.join(self.b.home, ".app", "x.conf"), "from B", OLD + 100)
        write(os.path.join(self.a.home, ".app", "y.conf"), "only A", OLD + 200)
        self.a.sync(".app", [".app"])

        stats = self.b.sync(".app", [".app"])

        assert stats["conflicts"] == 1
        assert read(os.path.join(self.b.home, ".app", "x.conf")) == "from A"
        assert read(self.saved(self.b, "home", ".app", "x.conf")) == "from B"

    def test_dry_run_reports_without_saving(self):
        write(os.path.join(self.a.home, ".rc"), "base", OLD)
        self.a.sync(".rc", [".rc"])
        self.b.sync(".rc", [".rc"])
        write(os.path.join(self.a.home, ".rc"), "from A", OLD + 200)
        write(os.path.join(self.b.home, ".rc"), "from B", OLD + 100)
        self.a.sync(".rc", [".rc"])

        stats = self.b.sync(".rc", [".rc"], dry_run=True)

        assert stats["conflicts"] == 1
        assert read(os.path.join(self.b.home, ".rc")) == "from B"
        assert not os.path.exists(self.b.conflicts_dir)

    def test_no_snapshot_means_plain_newest_wins(self):
        write(os.path.join(self.b.home, ".rc"), "from B", OLD + 100)
        write(os.path.join(self.backup, ".rc"), "from A", OLD + 200)

        stats = self.b.sync(".rc", [".rc"])

        assert stats["conflicts"] == 0
        assert read(os.path.join(self.b.home, ".rc")) == "from A"


if __name__ == "__main__":
    unittest.main()
