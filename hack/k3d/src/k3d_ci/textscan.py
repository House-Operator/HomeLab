"""Line-oriented text checks (what the shell scripts did with grep), without regex."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

BLANKS = " \t\r\v\f"  # POSIX [[:space:]] within one line


def mentions_kind(text: str, kind: str) -> bool:
    """True if a line has `kind:`, optional blanks, then `kind` (grep -E 'kind:[[:space:]]*K')."""
    return any(_followed_by(line, "kind:", kind, BLANKS) for line in text.split("\n"))


def sets_field(text: str, field: str, value: str) -> bool:
    """True if some line has `field:`, optional spaces, then `value` (grep 'field: *value')."""
    return any(_followed_by(line, f"{field}:", value, " ") for line in text.split("\n"))


def _followed_by(line: str, marker: str, word: str, blanks: str) -> bool:
    start = line.find(marker)
    while start >= 0:
        if line[start + len(marker) :].lstrip(blanks).startswith(word):
            return True
        start = line.find(marker, start + 1)
    return False


def read_text_lenient(path: Path) -> str:
    """File content for scanning; undecodable bytes never abort a scan."""
    return path.read_bytes().decode("utf-8", errors="replace")


def iter_files(root: Path, suffixes: tuple[str, ...] = ()) -> Iterator[Path]:
    """Regular files under root (symlinks are not followed), optionally filtered by suffix."""
    for directory, _subdirectories, names in root.walk(follow_symlinks=False):
        for name in names:
            path = directory / name
            if (
                (not suffixes or name.endswith(suffixes))
                and not path.is_symlink()
                and path.is_file()
            ):
                yield path
