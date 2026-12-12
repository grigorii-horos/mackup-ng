"""`mackup check`: validate every config mackup-ng reads, without syncing.

Most config mistakes are not errors at run time: a typo in an application id,
a key under the wrong TOML table or an unparsable custom config are reported
as a warning in the middle of a sync, or — before this command — not at all.
`check` gathers all of them in one place and exits non-zero when it finds
any, so it can also run in CI or a pre-commit hook.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import tomllib

from . import config, dirs
from .appsdb import ApplicationsDatabase

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return _ANSI_RE.sub("", text).strip()


def _strip_warning(text: str) -> str:
    text = _plain(text)
    for prefix in ("Warning: ", "Error: "):
        if text.startswith(prefix):
            return text[len(prefix) :]
    return text


def check_main_config(
    config_file: str | None,
) -> tuple[config.Config | None, list[str]]:
    """Load config.toml; return it (None when unusable) and its problems."""
    problems: list[str] = []
    config._reset_unknown_key_warning()  # noqa: SLF001 — report them again
    captured = io.StringIO()
    cfg: config.Config | None = None
    try:
        with contextlib.redirect_stdout(captured):
            cfg = config.Config(config_file)
    except config.ConfigError as exc:
        problems.append(f"config.toml: {exc}")
    except SystemExit as exc:
        problems.append(_strip_warning(str(exc.code)))
    problems.extend(
        f"config.toml: {_strip_warning(line)}"
        for line in captured.getvalue().splitlines()
        if line.strip()
    )
    return cfg, problems


def check_selection(cfg: config.Config, app_db: ApplicationsDatabase) -> list[str]:
    """Application ids in [applications] that no config defines (typos)."""
    known = app_db.get_app_names()
    problems: list[str] = []
    for key, names in (("sync", cfg.apps_to_sync), ("ignore", cfg.apps_to_ignore)):
        problems.extend(
            f"config.toml: applications.{key} names an unknown application:"
            f" {name!r}"
            for name in sorted(names - known)
        )
    return problems


def _check_toml_dir(directory: str, table: str, required: str | None) -> list[str]:
    """Each *.toml in ``directory`` must parse and carry a ``[table]``."""
    if not os.path.isdir(directory):
        return []
    problems: list[str] = []
    for filename in sorted(os.listdir(directory)):
        if not filename.endswith(".toml"):
            continue
        path = os.path.join(directory, filename)
        try:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            problems.append(f"{path}: not valid TOML: {exc}")
            continue
        section = data.get(table)
        if not isinstance(section, dict):
            problems.append(f"{path}: missing the [{table}] table, ignored")
            continue
        if required is not None and not isinstance(section.get(required), list):
            problems.append(f"{path}: [{table}] {required} must be a list")
    return problems


def run(config_file: str | None) -> list[str]:
    """Every problem found, as one line each; an empty list means all good."""
    cfg, problems = check_main_config(config_file)
    app_db = ApplicationsDatabase(quiet=True)
    problems.extend(app_db.warnings)
    if cfg is not None:
        problems.extend(check_selection(cfg, app_db))
    problems.extend(_check_toml_dir(dirs.custom_ignores_dir(), "ignore", "patterns"))
    problems.extend(_check_toml_dir(dirs.custom_markers_dir(), "marker", None))
    return problems
