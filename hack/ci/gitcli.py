"""One thin, shared wrapper around the git command line for the CI helpers in this directory."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

HEX = frozenset("0123456789abcdef")
COMMIT_ID_LENGTH = 40
NO_COMMIT = "0" * COMMIT_ID_LENGTH  # what GitHub sends as `before` for a new branch


def is_commit_id(value: str) -> bool:
    """A full lower-case hex commit id (never an abbreviation, a ref or an option)."""
    return len(value) == COMMIT_ID_LENGTH and set(value) <= HEX


class GitError(Exception):
    """A git command failed; the message is short and safe to show in a log."""


@dataclass
class Git:
    """git in one directory. Credentials travel only through `env`, never through argv."""

    directory: Path
    env: Mapping[str, str]

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=self.directory,
            env={**os.environ, **self.env},
            capture_output=True,
            text=True,
            check=False,
        )
        if check and done.returncode != 0:
            raise GitError(f"git {args[0]} failed: {done.stderr.strip()[:500]}")
        return done

    def out(self, *args: str) -> str:
        return self.run(*args).stdout.strip()
