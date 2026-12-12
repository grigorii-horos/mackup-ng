"""`mackup diff`: show *what* differs, not just that something does.

`status` says a file would be backed up or restored, `trash` says a version
was saved; neither shows the change itself, which is what decides whether a
`restore` is worth it. This prints a unified diff, from the older reference
(the backup copy, or the saved version) to the copy in your home directory.
"""

from __future__ import annotations

import difflib
import os

from . import deletions, ignore, utils

# Larger text files are compared, but not printed line by line.
MAX_DIFF_BYTES: int = 1024 * 1024


def _read_text(path: str) -> list[str] | None:
    """The file's lines, or None when it is binary or too large to print."""
    try:
        if os.path.getsize(path) > MAX_DIFF_BYTES:
            return None
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return None


def _same(left: str, right: str) -> bool:
    try:
        with open(left, "rb") as a, open(right, "rb") as b:
            return a.read() == b.read()
    except OSError:
        return False


def _color(line: str) -> str:
    if line.startswith(("+++", "---")):
        return utils.style_text(line, bold=True)
    if line.startswith("+"):
        return utils.style_text(line, color=utils.AnsiColor.GREEN)
    if line.startswith("-"):
        return utils.style_text(line, color=utils.AnsiColor.RED)
    if line.startswith("@@"):
        return utils.style_text(line, color=utils.AnsiColor.CYAN)
    return line


def file_diff(old: str, new: str, old_label: str, new_label: str) -> list[str]:
    """Diff lines between two regular files; empty when they are identical."""
    if _same(old, new):
        return []
    old_lines, new_lines = _read_text(old), _read_text(new)
    if old_lines is None or new_lines is None:
        return [f"Binary or large files {old_label} and {new_label} differ"]
    return [
        _color(line.rstrip("\n"))
        for line in difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=old_label,
            tofile=new_label,
        )
    ]


def compare(
    old: str,
    new: str,
    old_label: str,
    new_label: str,
    globs: ignore.Globs = (),
) -> list[str]:
    """Diff two files or two directory trees; empty when they agree."""
    old_exists, new_exists = os.path.lexists(old), os.path.lexists(new)
    if not old_exists and not new_exists:
        return [f"Neither {old_label} nor {new_label} exists"]
    if not old_exists:
        return [f"Only in {new_label}"]
    if not new_exists:
        return [f"Only in {old_label}"]
    if os.path.isdir(old) != os.path.isdir(new):
        return [f"{old_label} and {new_label} are not both directories"]
    if not os.path.isdir(old):
        return file_diff(old, new, old_label, new_label)
    lines: list[str] = []
    old_files = deletions.member_files(old, globs)
    new_files = deletions.member_files(new, globs)
    for rel in sorted(old_files | new_files):
        left_label = os.path.join(old_label, rel)
        right_label = os.path.join(new_label, rel)
        if rel not in new_files:
            lines.append(f"Only in {left_label}")
        elif rel not in old_files:
            lines.append(f"Only in {right_label}")
        else:
            lines.extend(
                file_diff(
                    os.path.join(old, rel),
                    os.path.join(new, rel),
                    left_label,
                    right_label,
                ),
            )
    return lines
