"""One thin, shared wrapper around the git command line for the CI helpers in this directory.

Security properties (OWASP A03/A09): argv lists only (no shell), a minimal allow-listed child
environment (nothing else of the runner's environment reaches git), credentials only through
the explicit `env` mapping, a timeout on every call, and error text that is short and one line.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

HEX = frozenset("0123456789abcdef")
ALNUM = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
NAME_CHARS = ALNUM | frozenset("._-")
BRANCH_CHARS = NAME_CHARS | frozenset("/")
COMMIT_ID_LENGTH = 40
NO_COMMIT = "0" * COMMIT_ID_LENGTH  # what GitHub sends as `before` for a new branch
INHERITED_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TERM")
DEFAULT_TIMEOUT = 300.0
ERROR_LIMIT = 300


def is_commit_id(value: str) -> bool:
    """A full lower-case hex commit id (never an abbreviation, a ref or an option)."""
    return len(value) == COMMIT_ID_LENGTH and set(value) <= HEX


def is_branch_name(value: str) -> bool:
    """Plain ref characters only, starting with a letter or digit (never an option or a path)."""
    return (
        bool(value)
        and value[0] in ALNUM
        and set(value) <= BRANCH_CHARS
        and ".." not in value
        and "//" not in value
        and not value.endswith(("/", ".lock", "."))
    )


def child_environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The few variables a child process needs, plus exactly what the caller adds."""
    base = {name: os.environ[name] for name in INHERITED_ENV if name in os.environ}
    return {**base, **(extra or {})}


class GitError(Exception):
    """A git command failed; the message is short and safe to show in a log."""


@dataclass
class Git:
    """git in one directory. Credentials travel only through `env`, never through argv."""

    directory: Path
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    timeout: float = DEFAULT_TIMEOUT

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        try:
            done = subprocess.run(  # noqa: S603
                ["git", *args],  # noqa: S607
                cwd=self.directory,
                env=child_environment(self.env),
                capture_output=True,
                text=True,
                check=False,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            raise GitError(f"git {args[0]} timed out after {self.timeout:g}s") from None
        if check and done.returncode != 0:
            detail = " ".join(done.stderr.split())[:ERROR_LIMIT]
            raise GitError(f"git {args[0]} failed: {detail}")
        return done

    def out(self, *args: str) -> str:
        return self.run(*args).stdout.strip()

    def names(self, *args: str) -> tuple[str, ...]:
        """Paths from a `git ... --name-only -z` command (NUL-separated: any file name is safe)."""
        return tuple(sorted(name for name in self.run(*args).stdout.split("\0") if name))
