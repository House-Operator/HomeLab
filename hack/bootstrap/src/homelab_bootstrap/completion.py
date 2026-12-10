"""What Tab offers for each argument: the right kind of path, not every file in the directory.

`argcomplete` falls back to "all files" for a path argument. These completers narrow it: the
encrypted input is a `*.gpg` file, a work/repo directory is a directory, and so on (directories
are always offered so you can walk into them).
"""

from __future__ import annotations

import argparse

from argcomplete.completers import DirectoriesCompleter, FilesCompleter

GPG_FILES = FilesCompleter(allowednames=("gpg",))
YAML_FILES = FilesCompleter(allowednames=("yaml", "yml"))
TFVARS_FILES = FilesCompleter(allowednames=("tfvars",))
DIRECTORIES = DirectoriesCompleter()


def complete_with(action: argparse.Action, completer: object) -> argparse.Action:
    """Attach `completer` to the argument `add_argument` returned (argcomplete reads it)."""
    action.completer = completer  # pyright: ignore[reportAttributeAccessIssue]
    return action
