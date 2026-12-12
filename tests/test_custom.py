"""`mackup add` / `forget`: text edits of custom app configs."""

import os
import tomllib

import pytest

from mackup_ng import custom


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    return tmp_path


def config_text(home, app="local"):
    return (home / ".config" / "mackup" / "applications" / f"{app}.toml").read_text()


def write_app(home, text, app="local"):
    path = home / ".config" / "mackup" / "applications" / f"{app}.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_add_creates_a_new_config(home):
    custom.add("local", ".bashrc")
    data = tomllib.loads(config_text(home))
    assert data == {"name": "Local files", "files": [".bashrc"]}


@pytest.mark.parametrize(
    "before",
    [
        'name = "X"\nfiles = [\n    ".a",\n]\n',
        'name = "X"\nfiles = [\n    ".a"\n]\n',
        'name = "X"\nfiles = [".a"]\n',
        'name = "X"\nfiles = [".a",]\n',
        'name = "X"\nfiles = []\n',
        'name = "X"\nfiles = [\n    ".a",  # keep me\n]\n',
        'name = "X"\nfiles = [\n    "[mac:x,y]/z",\n]\n[when]\nos = ["linux"]\n',
        'name = "X"\n\n[when]\nos = ["linux"]\n',
        'name = "X"\n',
        'name = "X"\nfiles = [\n    "a]b",\n]\n[[block]]\nfiles = [".b"]\n',
    ],
)
def test_add_appends_without_changing_anything_else(home, before):
    write_app(home, before)
    data = tomllib.loads(before)
    custom.add("local", ".new")
    after = config_text(home)
    expected = dict(data)
    expected["files"] = [*data.get("files", []), ".new"]
    assert tomllib.loads(after) == expected


def test_add_keeps_comments(home):
    write_app(home, 'name = "X"\nfiles = [\n    ".a",  # keep me\n]\n')
    custom.add("local", ".new")
    assert "# keep me" in config_text(home)
    assert config_text(home).endswith('    ".new",\n]\n')


def test_add_refuses_a_duplicate(home):
    write_app(home, 'files = [".a"]\n')
    with pytest.raises(custom.EditError, match="already listed"):
        custom.add("local", ".a")


def test_add_refuses_template_characters(home):
    with pytest.raises(custom.EditError, match="templating"):
        custom.add("local", ".config/{weird}")


def test_add_refuses_invalid_app_id(home):
    with pytest.raises(custom.EditError, match="invalid application id"):
        custom.add("../evil", ".a")


def test_dry_run_writes_nothing(home):
    custom.add("local", ".a", dry_run=True)
    assert not (home / ".config" / "mackup" / "applications").exists()


def test_home_relative(home):
    assert custom.home_relative(str(home / ".x")) == ".x"
    assert custom.home_relative("~/.y/z") == os.path.join(".y", "z")
    with pytest.raises(custom.EditError, match="not inside your home"):
        custom.home_relative("/etc/passwd")


@pytest.mark.parametrize(
    "before",
    [
        'files = [\n    ".a",\n    ".gone",\n    ".b",\n]\n',
        'files = [\n    ".a",\n    ".gone"  # c\n]\n',
        'files = [".a", ".gone"]\n',
        'files = [".gone"]\n[[block]]\nfiles = [".b"]\n',
        'files = [".a"]\n[[block]]\nfiles = [\n    ".gone",\n]\n',
    ],
)
def test_forget_removes_only_that_entry(home, before):
    write_app(home, before)
    custom.forget("local", ".gone")
    after = tomllib.loads(config_text(home))
    assert ".gone" not in str(after)
    assert ".a" in str(after) or ".b" in str(after)


def test_forget_unknown_entry(home):
    write_app(home, 'files = [".a"]\n')
    with pytest.raises(custom.EditError, match="not listed"):
        custom.forget("local", ".b")


def test_custom_configs_listing(home):
    write_app(home, 'files = [".a"]\n', app="one")
    write_app(home, '[[block]]\nfiles = [".a"]\n', app="two")
    write_app(home, 'files = [".b"]\n', app="three")
    assert custom.custom_configs_listing(".a") == ["one", "two"]
