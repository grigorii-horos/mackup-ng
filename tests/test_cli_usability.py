"""CLI: status, sync <app>, add/forget, check, trash/restore, conflicts."""

import os
import sys
import time
from unittest.mock import patch

import pytest

from mackup_ng import conflicts, deletions, ignore, utils
from mackup_ng.main import main

from .conftest import write_config

OLD = 1_000_000_000


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    storage = tmp_path / "storage"
    home.mkdir()
    storage.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setattr(utils, "FORCE_YES", True)
    monkeypatch.setattr(utils, "FORCE_NO", False)
    write_config(
        str(home / ".config" / "mackup" / "config.toml"),
        storage_path=str(storage),
        sync=["one", "two", "local"],
    )
    apps = home / ".config" / "mackup" / "applications"
    apps.mkdir(parents=True)
    (apps / "one.toml").write_text('name = "One"\nfiles = [".one"]\n')
    (apps / "two.toml").write_text('name = "Two"\nfiles = [".two"]\n')
    ignore.load_globs.cache_clear()
    with patch("mackup_ng.update.fetch_latest", return_value=None):
        yield {"home": home, "backup": storage / "Mackup", "apps": apps}
    ignore.load_globs.cache_clear()


def run(*argv):
    with patch.object(sys, "argv", ["mackup", *argv]):
        main()


def put(path, content, mtime=OLD):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    os.utime(path, (mtime, mtime))


def test_sync_named_application_only(env, capsys):
    put(env["home"] / ".one", "1")
    put(env["home"] / ".two", "2")
    run("sync", "one")
    assert (env["backup"] / ".one").exists()
    assert not (env["backup"] / ".two").exists()


def test_sync_unknown_application_fails(env):
    with pytest.raises(SystemExit):
        run("sync", "nope")


def test_status_lists_pending_changes(env, capsys):
    put(env["home"] / ".one", "1")
    run("status")
    out = capsys.readouterr().out
    assert "~/.one" in out
    assert "1 to back up" in out
    assert not (env["backup"] / ".one").exists()


def test_status_in_sync(env, capsys):
    put(env["home"] / ".one", "1")
    run("sync")
    capsys.readouterr()
    run("status")
    assert "Everything is in sync." in capsys.readouterr().out


def test_add_then_sync_then_forget(env, capsys):
    put(env["home"] / ".notes" / "a.txt", "a")
    run("add", "~/.notes")
    out = capsys.readouterr().out
    assert "Added ~/.notes" in out
    assert (env["apps"] / "local.toml").exists()
    run("sync")
    assert (env["backup"] / ".notes" / "a.txt").exists()
    run("forget", str(env["home"] / ".notes"))
    assert ".notes" not in (env["apps"] / "local.toml").read_text()
    # The backup copy is left alone.
    assert (env["backup"] / ".notes" / "a.txt").exists()


def test_add_skips_a_path_another_config_syncs(env, capsys):
    put(env["home"] / ".one", "1")
    run("add", "~/.one")
    assert "already synced by one" in capsys.readouterr().out
    assert not (env["apps"] / "local.toml").exists()


def test_add_missing_path_fails(env):
    with pytest.raises(SystemExit):
        run("add", "~/.missing")


def test_check_reports_problems(env, capsys):
    write_config(
        str(env["home"] / ".config" / "mackup" / "config.toml"),
        storage_path=str(env["backup"].parent),
        sync=["one", "tpyo"],
    )
    (env["apps"] / "broken.toml").write_text("files = [\n")
    (env["apps"] / "late.toml").write_text('name = "L"\n[when]\nos = "linux"\nfiles = [".x"]\n')
    with pytest.raises(SystemExit):
        run("check")
    out = capsys.readouterr().out
    assert "tpyo" in out
    assert "broken.toml: not valid TOML" in out
    assert "late: unrecognized [when] key(s): files" in out


def test_check_clean(env, capsys):
    (env["apps"] / "local.toml").write_text('files = [".l"]\n')
    run("check")
    assert "No problems found" in capsys.readouterr().out


def test_deleted_file_can_be_restored(env, capsys):
    put(env["home"] / ".one", "precious")
    run("sync")
    (env["home"] / ".one").unlink()
    run("sync")
    assert not (env["backup"] / ".one").exists()
    capsys.readouterr()
    run("trash")
    assert "1 file(s), deleted" in capsys.readouterr().out
    # Deleted here, so only the backup copy went to the trash: it comes back
    # into the backup folder, and the next sync brings it home again.
    run("restore", "~/.one")
    assert (env["backup"] / ".one").read_text() == "precious"
    run("sync")
    assert (env["backup"] / ".one").read_text() == "precious"
    assert (env["home"] / ".one").read_text() == "precious"


def test_conflict_copy_is_kept_and_restorable(env, capsys):
    put(env["home"] / ".one", "base")
    run("sync")
    # Another machine edits the backup copy; this one edits its own copy.
    put(env["backup"] / ".one", "remote edit", OLD + 200)
    put(env["home"] / ".one", "local edit", OLD + 100)
    capsys.readouterr()
    run("sync")
    out = capsys.readouterr().out
    assert "1 conflict(s)" in out
    assert (env["home"] / ".one").read_text() == "remote edit"
    saved = list((env["backup"] / conflicts.CONFLICTS_DIRNAME).rglob(".one"))
    assert [p.read_text() for p in saved] == ["local edit"]

    run("restore", "~/.one")
    assert (env["home"] / ".one").read_text() == "local edit"
    # The version it replaced went to the trash, and the restored edit wins.
    trashed = list((env["backup"] / deletions.TRASH_DIRNAME).rglob(".one"))
    assert [p.read_text() for p in trashed] == ["remote edit"]
    time.sleep(0.01)
    run("sync")
    assert (env["backup"] / ".one").read_text() == "local edit"


def test_status_reports_a_deleted_file_once(env, capsys):
    put(env["home"] / ".one", "1")
    run("sync")
    (env["home"] / ".one").unlink()
    capsys.readouterr()
    run("status")
    out = capsys.readouterr().out
    assert ".one (deleted on this machine)" in out
    assert "to restore" not in out
    assert (env["backup"] / ".one").exists()


def test_restore_unknown_path_fails(env):
    with pytest.raises(SystemExit):
        run("restore", "~/.nothing")
