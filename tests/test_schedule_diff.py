"""diff, trash --purge, schedule, --notify."""

import os
import plistlib
import sys
import time
from unittest.mock import patch

import pytest

from mackup_ng import conflicts, deletions, ignore, notify, recovery, schedule, utils
from mackup_ng.main import main

from .conftest import write_config

OLD = 1_000_000_000


def put(path, content, mtime=OLD):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    os.utime(path, (mtime, mtime))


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
        sync=["one", "dir"],
    )
    apps = home / ".config" / "mackup" / "applications"
    apps.mkdir(parents=True)
    (apps / "one.toml").write_text('name = "One"\nfiles = [".one"]\n')
    (apps / "dir.toml").write_text('name = "Dir"\nfiles = [".dir"]\n')
    ignore.load_globs.cache_clear()
    with patch("mackup_ng.update.fetch_latest", return_value=None):
        yield home, storage / "Mackup"
    ignore.load_globs.cache_clear()


def run(*argv):
    with patch.object(sys, "argv", ["mackup", *argv]):
        main()


# ------------------------------------------------------------------ diff


def test_diff_shows_the_change(env, capsys):
    home, _backup = env
    put(home / ".one", "a\nb\n")
    run("sync")
    put(home / ".one", "a\nc\n", OLD + 10)
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        run("diff", "~/.one")
    assert exc.value.code == 1
    out = utils.strip_ansi(capsys.readouterr().out)
    assert "--- <backup>/.one" in out
    assert "+++ ~/.one" in out
    assert "-b" in out
    assert "+c" in out


def test_diff_identical(env, capsys):
    home, _backup = env
    put(home / ".one", "same\n")
    run("sync")
    capsys.readouterr()
    run("diff", "~/.one")
    assert "~/.one: no differences" in capsys.readouterr().out


def test_diff_directory_and_file_inside(env, capsys):
    home, _backup = env
    put(home / ".dir" / "a", "1\n")
    run("sync")
    put(home / ".dir" / "a", "2\n", OLD + 10)
    put(home / ".dir" / "new", "x\n", OLD + 10)
    capsys.readouterr()
    with pytest.raises(SystemExit):
        run("diff", "~/.dir")
    out = utils.strip_ansi(capsys.readouterr().out)
    assert "+2" in out
    assert "Only in ~/.dir/new" in out
    with pytest.raises(SystemExit):
        run("diff", "~/.dir/a")
    assert "+2" in utils.strip_ansi(capsys.readouterr().out)


def test_diff_binary(env, capsys):
    home, _backup = env
    (home / ".one").write_bytes(b"\0\1")
    run("sync")
    (home / ".one").write_bytes(b"\0\2")
    capsys.readouterr()
    with pytest.raises(SystemExit):
        run("diff", "~/.one")
    assert "Binary or large files" in capsys.readouterr().out


def test_diff_unmanaged(env, capsys):
    with pytest.raises(SystemExit):
        run("diff", "~/.nope")
    assert "not managed" in capsys.readouterr().out


def test_diff_saved_conflict_copy(env, capsys):
    home, backup = env
    put(home / ".one", "base\n")
    run("sync")
    put(backup / ".one", "remote\n", OLD + 200)
    put(home / ".one", "local\n", OLD + 100)
    run("sync")
    capsys.readouterr()
    with pytest.raises(SystemExit):
        run("diff", "--saved", "~/.one")
    out = utils.strip_ansi(capsys.readouterr().out)
    assert "-local" in out
    assert "+remote" in out


# ------------------------------------------------------------------ purge


def make_run(backup, kind_dir, name, files=("home/.x",)):
    for rel in files:
        put(backup / kind_dir / name / rel, "x")


def test_purge_deletes_only_old_runs(env, capsys):
    _home, backup = env
    old = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - 100 * 86400))
    new = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - 86400))
    make_run(backup, deletions.TRASH_DIRNAME, f"{old}-host")
    make_run(backup, conflicts.CONFLICTS_DIRNAME, f"{old}-host", ("backup/.a", "backup/.b"))
    make_run(backup, deletions.TRASH_DIRNAME, f"{new}-host")
    run("trash", "--purge")
    assert "Deleted 3 file(s)" in capsys.readouterr().out
    names = [r.name for r in recovery.list_runs(str(backup))]
    assert names == [f"{new}-host"]


def test_purge_dry_run_and_refusal_keep_everything(env, monkeypatch, capsys):
    _home, backup = env
    old = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - 100 * 86400))
    make_run(backup, deletions.TRASH_DIRNAME, f"{old}-host")
    run("--dry-run", "trash", "--purge")
    assert "Would delete 1 file(s)" in capsys.readouterr().out
    monkeypatch.setattr(utils, "FORCE_YES", False)
    monkeypatch.setattr(utils, "FORCE_NO", True)
    with pytest.raises(SystemExit):
        run("trash", "--purge")
    run("trash", "--purge", "--older-than=1000")
    assert len(recovery.list_runs(str(backup))) == 1


def test_expired_ignores_unparsable_names():
    run_ = recovery.Run("trash", "garbage", "/x", ())
    assert recovery.expired([run_], 0) == []


# ------------------------------------------------------------------ schedule


def test_systemd_plan(env):
    plan = schedule.systemd_plan("/opt/bin/mackup-ng", 15)
    service, timer = plan.files
    assert service.endswith("systemd/user/mackup-sync.service")
    assert "ExecStart=/opt/bin/mackup-ng sync --notify" in plan.files[service]
    assert "OnUnitActiveSec=15min" in plan.files[timer]
    assert plan.enable[-1] == [
        "systemctl", "--user", "enable", "--now", "mackup-sync.timer",
    ]


def test_systemd_plan_quotes_paths_with_spaces(env):
    plan = schedule.systemd_plan("/opt/my bin/mackup-ng", 15)
    service = next(iter(plan.files))
    assert 'ExecStart="/opt/my bin/mackup-ng" sync --notify' in plan.files[service]


def test_launchd_plan_is_valid_plist(env):
    plan = schedule.launchd_plan("/opt/bin/mackup-ng", 30)
    path, content = next(iter(plan.files.items()))
    assert path.endswith(f"Library/LaunchAgents/{schedule.LABEL}.plist")
    data = plistlib.loads(content.encode())
    assert data["ProgramArguments"] == ["/opt/bin/mackup-ng", "sync", "--notify"]
    assert data["StartInterval"] == 1800


def test_enable_and_disable_write_and_remove_files(env):
    plan = schedule.systemd_plan("/opt/bin/mackup-ng", 60)
    with patch("mackup_ng.schedule._run", return_value="") as ran:
        schedule.enable(plan)
        assert all(os.path.exists(p) for p in plan.files)
        assert [c.args[0] for c in ran.call_args_list] == plan.enable
        ran.reset_mock()
        schedule.disable(plan)
        assert not any(os.path.exists(p) for p in plan.files)
        assert [c.args[0] for c in ran.call_args_list] == plan.disable


def test_enable_dry_run_writes_nothing(env):
    plan = schedule.systemd_plan("/opt/bin/mackup-ng", 60)
    with patch("mackup_ng.schedule._run") as ran:
        lines = schedule.enable(plan, dry_run=True)
    ran.assert_not_called()
    assert not any(os.path.exists(p) for p in plan.files)
    assert lines[0].startswith("Would write")


def test_schedule_unsupported_os(env, capsys):
    with (
        patch("mackup_ng.hooks.os_kind", return_value="windows"),
        pytest.raises(SystemExit) as exc,
    ):
        run("schedule", "enable")
    assert "not supported on windows" in str(exc.value.code)


def test_schedule_status_is_not_sync_status(env, capsys):
    plan = schedule.systemd_plan("/opt/bin/mackup-ng", 60)
    with patch("mackup_ng.schedule.plan_for_this_machine", return_value=plan):
        run("schedule", "status")
    out = capsys.readouterr().out
    assert "No schedule is installed" in out
    assert "Everything is in sync" not in out


def test_schedule_bad_interval(env):
    with pytest.raises(SystemExit):
        run("schedule", "enable", "--every=soon")


# ------------------------------------------------------------------ notify


def test_notify_picks_notify_send_on_linux():
    with (
        patch("mackup_ng.hooks.os_kind", return_value="linux"),
        patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n == "notify-send" else None),
        patch("subprocess.run") as ran,
    ):
        ran.return_value.returncode = 0
        assert notify.send("hello")
    assert ran.call_args.args[0][:1] == ["notify-send"]
    assert ran.call_args.args[0][-1] == "hello"


def test_notify_without_a_notifier_is_silent():
    with patch("shutil.which", return_value=None):
        assert notify.send("hello") is False


def test_notify_failure_is_swallowed():
    with (
        patch("mackup_ng.hooks.os_kind", return_value="linux"),
        patch("shutil.which", return_value="/usr/bin/notify-send"),
        patch("subprocess.run", side_effect=OSError("boom")),
    ):
        assert notify.send("hello") is False


def test_sync_notify_reports_conflicts(env):
    home, backup = env
    put(home / ".one", "base")
    run("sync")
    put(backup / ".one", "remote", OLD + 200)
    put(home / ".one", "local", OLD + 100)
    with patch("mackup_ng.notify.send") as sent:
        run("sync", "--notify")
    assert "1 conflict(s)" in sent.call_args.args[0]


def test_sync_notify_reports_a_stopped_sync(env, monkeypatch):
    home, backup = env
    for i in range(6):
        put(home / ".dir" / f"f{i}", "x")
    run("sync")
    for i in range(6):
        (backup / ".dir" / f"f{i}").unlink()
    tomb = backup / deletions.TOMBSTONES_DIRNAME / "other.json"
    tomb.parent.mkdir(parents=True, exist_ok=True)
    tomb.write_text(f'{{".dir": {time.time() + 10}}}')
    monkeypatch.setattr(utils, "FORCE_YES", False)
    monkeypatch.setattr(utils, "FORCE_NO", True)
    with patch("mackup_ng.notify.send") as sent, pytest.raises(SystemExit):
        run("sync", "--notify")
    assert sent.call_args.args[0].startswith("Sync stopped:")


def test_sync_without_notify_sends_nothing(env):
    home, _backup = env
    put(home / ".one", "x")
    with patch("mackup_ng.notify.send") as sent:
        run("sync")
    sent.assert_not_called()
