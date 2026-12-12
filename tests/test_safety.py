"""Same-content skip, risky-deletion confirmation, the hosts registry."""

import json
import os
import sys
import time
from unittest.mock import Mock, patch

import pytest

from mackup_ng import deletions, hosts, ignore, utils
from mackup_ng.application import ApplicationProfile
from mackup_ng.mackup import Mackup
from mackup_ng.main import main

from .conftest import write_config

OLD = 1_000_000_000


def put(path, content, mtime=OLD):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    os.utime(path, (mtime, mtime))


# ------------------------------------------------------------ same content


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home, backup = tmp_path / "home", tmp_path / "backup"
    home.mkdir()
    backup.mkdir()
    monkeypatch.setenv("HOME", str(home))
    mackup = Mock(spec=Mackup)
    mackup.mackup_folder = str(backup)

    def make(dry_run=False):
        return ApplicationProfile(mackup, dry_run, False)

    return home, backup, make


def test_same_content_is_not_copied_only_retimed(profile):
    home, backup, make = profile
    put(home / ".rc", "same", OLD + 100)
    put(backup / ".rc", "same", OLD)
    inode = (backup / ".rc").stat().st_ino

    stats = make().sync_group(".rc", [".rc"])

    assert stats["backed_up"] == 0
    assert stats["skipped"] == 1
    assert (backup / ".rc").stat().st_ino == inode
    assert (backup / ".rc").stat().st_mtime == OLD + 100


def test_same_content_dry_run_changes_nothing(profile):
    home, backup, make = profile
    put(home / ".rc", "same", OLD + 100)
    put(backup / ".rc", "same", OLD)
    stats = make(dry_run=True).sync_group(".rc", [".rc"])
    assert stats["backed_up"] == 0
    assert (backup / ".rc").stat().st_mtime == OLD


def test_different_content_still_copied(profile):
    home, backup, make = profile
    put(home / ".rc", "new", OLD + 100)
    put(backup / ".rc", "old", OLD)
    assert make().sync_group(".rc", [".rc"])["backed_up"] == 1
    assert (backup / ".rc").read_text() == "new"


def test_same_content_inside_a_directory(profile):
    home, backup, make = profile
    put(home / ".app" / "a", "same", OLD + 100)
    put(backup / ".app" / "a", "same", OLD)
    stats = make().sync_group(".app", [".app"])
    assert stats["synchronized"] == 0
    assert (backup / ".app" / "a").stat().st_mtime == OLD + 100


def test_a_newer_subdirectory_mtime_alone_is_not_a_change(profile):
    home, backup, make = profile
    put(home / ".app" / "sub" / "a", "x", OLD)
    make().sync_group(".app", [".app"])
    # Writing inside a directory moves its mtime: that is not content.
    os.utime(backup / ".app" / "sub", (OLD + 500, OLD + 500))

    stats = make().sync_group(".app", [".app"])

    assert stats["synchronized"] == 0
    assert stats["skipped"] == 1


# ------------------------------------------------------------ risky deletions


def remote(key, host="other"):
    return deletions.Deletion(key, False, [], host)


def test_risks_flag_mackups_own_configs(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    plan = [remote(".config/mackup/applications/x.toml")]
    assert deletions.risks(plan, str(tmp_path)) == [
        "1 of them are mackup's own configs (~/.config/mackup)",
    ]


def test_risks_flag_a_batch_from_one_host(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    few = [remote(f".f{i}") for i in range(deletions.REMOTE_CONFIRM_THRESHOLD - 1)]
    assert deletions.risks(few, str(tmp_path)) == []
    many = [remote(f".f{i}") for i in range(deletions.REMOTE_CONFIRM_THRESHOLD)]
    assert deletions.risks(many, str(tmp_path)) == [
        f"{deletions.REMOTE_CONFIRM_THRESHOLD} were deleted on other",
    ]


def test_local_deletions_are_not_risky(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    plan = [deletions.Deletion(f".f{i}", True, []) for i in range(10)]
    assert deletions.risks(plan, str(tmp_path)) == []


# ------------------------------------------------------------ hosts


def test_record_and_report(tmp_path):
    hosts.record(str(tmp_path), "3.3.0", now=OLD)
    me = deletions.host_name()
    data = hosts.load(str(tmp_path))
    assert data[me]["version"] == "3.3.0"
    lines = hosts.report(str(tmp_path), "3.3.0")
    assert lines[0].startswith(me)
    assert "this machine" in lines[0]


def test_outdated_recent_hosts_warn(tmp_path):
    folder = tmp_path / hosts.HOSTS_DIRNAME
    folder.mkdir()
    now = time.time()
    (folder / "old.json").write_text(json.dumps({"version": "3.1.1", "last_sync": now}))
    (folder / "retired.json").write_text(
        json.dumps({"version": "3.0.0", "last_sync": now - hosts.STALE_AFTER - 1}),
    )
    (folder / "same.json").write_text(json.dumps({"version": "3.3.0", "last_sync": now}))
    assert hosts.outdated(hosts.load(str(tmp_path)), "3.3.0") == [("old", "3.1.1")]


def test_tombstone_only_hosts_are_listed_with_unknown_version(tmp_path):
    folder = tmp_path / deletions.TOMBSTONES_DIRNAME
    folder.mkdir()
    (folder / "ancient.json").write_text("{}")
    lines = hosts.report(str(tmp_path), "3.3.0")
    assert any("ancient" in line and "unknown" in line for line in lines)
    assert hosts.warnings(str(tmp_path), "3.3.0") == []


# ------------------------------------------------------------ CLI


@pytest.fixture
def env(tmp_path, monkeypatch):
    home, storage = tmp_path / "home", tmp_path / "storage"
    home.mkdir()
    storage.mkdir()
    for var, sub in (
        ("HOME", ""),
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_CACHE_HOME", ".cache"),
        ("XDG_STATE_HOME", ".local/state"),
        ("XDG_DATA_HOME", ".local/share"),
    ):
        monkeypatch.setenv(var, str(home / sub) if sub else str(home))
    monkeypatch.setattr(utils, "FORCE_YES", True)
    monkeypatch.setattr(utils, "FORCE_NO", False)
    write_config(
        str(home / ".config" / "mackup" / "config.toml"),
        storage_path=str(storage),
        sync=["one"],
    )
    apps = home / ".config" / "mackup" / "applications"
    apps.mkdir(parents=True)
    (apps / "one.toml").write_text('name = "One"\nfiles = [".one"]\n')
    ignore.load_globs.cache_clear()
    with patch("mackup_ng.update.fetch_latest", return_value=None):
        yield home, storage / "Mackup"
    ignore.load_globs.cache_clear()


def run(*argv):
    with patch.object(sys, "argv", ["mackup", *argv]):
        main()


def test_sync_records_this_host_and_warns_about_old_ones(env, capsys):
    home, backup = env
    put(home / ".one" / "f", "x")
    old = backup / hosts.HOSTS_DIRNAME / "laptop.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"version": "0.0.1", "last_sync": time.time()}))
    with patch("mackup_ng.main.VERSION", "3.3.0"):
        run("sync")
    out = capsys.readouterr().out
    assert "laptop runs mackup-ng 0.0.1" in out
    assert (backup / hosts.HOSTS_DIRNAME / f"{deletions.host_name()}.json").exists()


def test_remote_batch_deletion_needs_confirmation(env, monkeypatch, capsys):
    home, backup = env
    for i in range(deletions.REMOTE_CONFIRM_THRESHOLD):
        put(home / ".one" / f"f{i}", "x")
    run("sync")
    # Another machine deletes them all from the backup and tombstones them.
    for i in range(deletions.REMOTE_CONFIRM_THRESHOLD):
        (backup / ".one" / f"f{i}").unlink()
    tomb = backup / deletions.TOMBSTONES_DIRNAME / "other.json"
    tomb.parent.mkdir(parents=True, exist_ok=True)
    tomb.write_text(json.dumps({".one": time.time() + 10}))
    monkeypatch.setattr(utils, "FORCE_YES", False)
    monkeypatch.setattr(utils, "FORCE_NO", True)
    capsys.readouterr()
    with pytest.raises(SystemExit):
        run("sync")
    assert "were deleted on other" in capsys.readouterr().out
    assert all((home / ".one" / f"f{i}").exists() for i in range(5))
