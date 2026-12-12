"""`mackup add` / `mackup forget`: edit a custom application config for you.

Without these, syncing one more file means opening
``~/.config/mackup/applications/<app>.toml`` and remembering the format — and
the classic slip, a ``files = [...]`` written below a ``[when]`` header,
silently syncs nothing. These commands edit the TOML as text, so comments and
layout survive, and re-parse the result before writing it: an edit that would
change anything but the one entry is refused rather than written.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tomllib
from dataclasses import dataclass

from . import dirs

DEFAULT_APP: str = "local"
DEFAULT_APP_NAME: str = "Local files"

# Characters the path templating would read as a selector, brace group or
# variable. A path containing one cannot be written literally into `files`.
_TEMPLATE_CHARS = ("{", "}", "[", "]", "${")
_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_FILES_KEY_RE = re.compile(r"files\s*=\s*")


class EditError(Exception):
    """The config could not be edited safely; nothing was written."""


def app_path(app: str) -> str:
    """The custom config file of application id ``app``."""
    if not _APP_ID_RE.match(app):
        raise EditError(f"invalid application id: {app!r}")
    return os.path.join(dirs.custom_apps_dir(), f"{app}.toml")


def home_relative(path: str) -> str:
    """``path`` relative to $HOME; a relative path is taken as typed in a shell."""
    home = os.path.abspath(os.environ["HOME"])
    absolute = os.path.abspath(os.path.expanduser(path))
    if not absolute.startswith(home + os.sep):
        raise EditError(f"{path} is not inside your home directory")
    return os.path.relpath(absolute, home)


def check_literal(rel: str) -> None:
    """Refuse a path the templating engine would not read literally."""
    if any(token in rel for token in _TEMPLATE_CHARS):
        raise EditError(
            f"{rel} contains a character the path templating reads as syntax"
            " ({, }, [, ] or ${); add it to a config by hand",
        )


# ------------------------------------------------------------------ scanning


@dataclass
class _Layout:
    top_end: int  # index where the first table header starts (or len(text))
    open_idx: int | None = None  # the top-level `files` array's "["
    close_idx: int | None = None  # ... and its matching "]"
    last_sig: int | None = None  # last significant character inside it


def _skip_string(text: str, i: int) -> int:
    """Index just past the string literal starting at ``i``."""
    for quote in ('"""', "'''"):
        if text.startswith(quote, i):
            end = text.find(quote, i + 3)
            if end == -1:
                raise EditError("unterminated string")
            # A closing delimiter may be followed by up to two more quotes.
            end += 3
            extra = 0
            while end < len(text) and text[end] == quote[0] and extra < 2:  # noqa: PLR2004
                end += 1
                extra += 1
            return end
    quote = text[i]
    j = i + 1
    while j < len(text):
        if quote == '"' and text[j] == "\\":
            j += 2
            continue
        if text[j] == quote:
            return j + 1
        if text[j] == "\n":
            break
        j += 1
    raise EditError("unterminated string")


def _scan(text: str) -> _Layout:
    """Find the top level's end and its `files` array, honoring strings."""
    layout = _Layout(top_end=len(text))
    depth = 0
    line_start = True
    files_pending = False
    i = 0
    while i < len(text):
        char = text[i]
        if line_start and char in " \t":
            i += 1
            continue
        if line_start and depth == 0:
            if char == "[":
                layout.top_end = text.rfind("\n", 0, i) + 1
                return layout
            match = _FILES_KEY_RE.match(text, i)
            if match and layout.open_idx is None:
                files_pending = True
                i = match.end()
                line_start = False
                continue
        line_start = False
        if char in "\"'":
            i = _skip_string(text, i)
            if depth == 1 and layout.close_idx is None:
                layout.last_sig = i - 1
            continue
        if char == "#":
            newline = text.find("\n", i)
            i = len(text) if newline == -1 else newline
            continue
        if char == "\n":
            line_start = True
        elif char == "[":
            depth += 1
            if files_pending and depth == 1:
                layout.open_idx = i
                layout.last_sig = i
                files_pending = False
        elif char == "]":
            depth -= 1
            if depth == 0 and layout.open_idx is not None and layout.close_idx is None:
                layout.close_idx = i
        elif not char.isspace() and depth >= 1 and layout.close_idx is None:
            layout.last_sig = i
        i += 1
    return layout


# ------------------------------------------------------------------ editing


def _all_files(data: dict) -> list[str]:
    top = data.get("files")
    found = [str(p) for p in top] if isinstance(top, list) else []
    for block in data.get("block", []):
        if isinstance(block, dict) and isinstance(block.get("files"), list):
            found.extend(str(p) for p in block["files"])
    return found


def _parse(text: str, path: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise EditError(f"{path} is not valid TOML: {exc}") from exc


def insert_entry(text: str, entry: str) -> str:
    """``text`` with ``entry`` appended to its top-level `files` array."""
    quoted = json.dumps(entry, ensure_ascii=False)
    layout = _scan(text)
    if layout.open_idx is None or layout.close_idx is None:
        block = f"files = [\n    {quoted},\n]\n"
        head = text[: layout.top_end]
        if head and not head.endswith("\n"):
            head += "\n"
        tail = text[layout.top_end :]
        if tail:
            block += "\n"
        return head + block + tail
    assert layout.last_sig is not None
    open_idx, close_idx, last_sig = layout.open_idx, layout.close_idx, layout.last_sig
    multiline = "\n" in text[open_idx:close_idx]
    needs_comma = text[last_sig] not in ",["
    before = text[: last_sig + 1] + ("," if needs_comma else "")
    middle = text[last_sig + 1 : close_idx]
    if multiline:
        line_begin = text.rfind("\n", 0, close_idx) + 1
        if text[line_begin:close_idx].strip() == "":
            # The "]" sits on a line of its own: add a line above it.
            middle_head = text[last_sig + 1 : line_begin]
            closing_indent = text[line_begin:close_idx]
            return (
                before
                + middle_head
                + f"{closing_indent}    {quoted},\n"
                + text[line_begin:]
            )
    separator = "" if text[last_sig] == "[" else " "
    return before + separator + quoted + middle + text[close_idx:]


def remove_entry(text: str, entry: str) -> str:
    """``text`` without the ``files`` item ``entry`` (whole lines only)."""
    patterns = [
        json.dumps(entry, ensure_ascii=False),
        "'" + entry + "'",
    ]
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    removed = False
    for line in lines:
        stripped = line.strip()
        bare = stripped.split("#", 1)[0].strip() if "#" in stripped else stripped
        if any(bare in (p, p + ",") for p in patterns):
            removed = True
            continue
        kept.append(line)
    if not removed:
        for pattern in patterns:
            regex = re.compile(re.escape(pattern) + r"\s*,?\s*")
            new_text, count = regex.subn("", text, count=1)
            if count:
                return re.sub(r",\s*\]", "]", new_text, count=0)
        raise EditError(f"{entry} is not listed in this config")
    return "".join(kept)


def _expected_after_add(data: dict, entry: str) -> dict:
    expected = copy.deepcopy(data)
    expected.setdefault("files", [])
    expected["files"].append(entry)
    return expected


def _expected_after_remove(data: dict, entry: str) -> dict:
    expected = copy.deepcopy(data)
    if isinstance(expected.get("files"), list):
        expected["files"] = [p for p in expected["files"] if p != entry]
    for block in expected.get("block", []):
        if isinstance(block, dict) and isinstance(block.get("files"), list):
            block["files"] = [p for p in block["files"] if p != entry]
    return expected


def add(app: str, rel: str, *, dry_run: bool = False) -> str:
    """Append ``rel`` to the custom config ``app``; create it if needed.

    Returns the config's path. Raises EditError, writing nothing, when the
    edit cannot be made safely.
    """
    check_literal(rel)
    path = app_path(app)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        before = _parse(text, path)
        if rel in _all_files(before):
            raise EditError(f"{rel} is already listed in {path}")
        new_text = insert_entry(text, rel)
        if _parse(new_text, path) != _expected_after_add(before, rel):
            raise EditError(
                f"could not add {rel} to {path} without changing anything"
                " else; edit it by hand",
            )
    else:
        name = DEFAULT_APP_NAME if app == DEFAULT_APP else app
        new_text = (
            f"name = {json.dumps(name, ensure_ascii=False)}\n"
            f"files = [\n    {json.dumps(rel, ensure_ascii=False)},\n]\n"
        )
    if not dry_run:
        _write(path, new_text)
    return path


def forget(app: str, rel: str, *, dry_run: bool = False) -> str:
    """Remove ``rel`` from the custom config ``app``; return its path."""
    path = app_path(app)
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    before = _parse(text, path)
    if rel not in _all_files(before):
        raise EditError(f"{rel} is not listed in {path}")
    new_text = remove_entry(text, rel)
    if _parse(new_text, path) != _expected_after_remove(before, rel):
        raise EditError(
            f"could not remove {rel} from {path} without changing anything"
            " else; edit it by hand",
        )
    if not dry_run:
        _write(path, new_text)
    return path


def custom_configs_listing(rel: str) -> list[str]:
    """Ids of the custom configs whose `files` list ``rel`` literally."""
    folder = dirs.custom_apps_dir()
    if not os.path.isdir(folder):
        return []
    found: list[str] = []
    for filename in sorted(os.listdir(folder)):
        if not filename.endswith(".toml"):
            continue
        try:
            with open(os.path.join(folder, filename), "rb") as handle:
                data = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if rel in _all_files(data):
            found.append(filename[: -len(".toml")])
    return found


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)
