"""git, scoped to one working tree. Local operations only: the mirror is published through the
GitHub API (see `github`), so no commit is ever created, signed or pushed from here."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from k3d_ci.config import CiRef
from k3d_ci.process import CommandResult, CommandRunner

# Never block on a credential prompt.
NON_INTERACTIVE = {"GIT_TERMINAL_PROMPT": "0"}
DELETED = "D"


@dataclass(frozen=True)
class TreeChanges:
    """Paths (relative to the work tree) that differ from HEAD."""

    changed: tuple[str, ...]
    deleted: tuple[str, ...]

    @property
    def empty(self) -> bool:
        return not (self.changed or self.deleted)


class Git:
    def __init__(self, runner: CommandRunner, work_tree: Path) -> None:
        self._runner = runner
        self.work_tree = work_tree

    def toplevel(self) -> Path:
        return Path(self._git("rev-parse", "--show-toplevel").stdout.strip())

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").stdout.strip()

    def short_head(self) -> str:
        return self._git("rev-parse", "--short", "HEAD").stdout.strip()

    def remote_url(self, remote: str = "origin") -> str | None:
        result = self._git("remote", "get-url", remote, check=False)
        return result.stdout.strip() if result.ok else None

    def is_valid_branch(self, ref: CiRef) -> bool:
        return self._git("check-ref-format", ref.qualified, check=False).ok

    def add_detached_worktree(self, path: Path) -> None:
        """Check out the committed HEAD at `path`; uncommitted/untracked files never come along."""
        self._git("worktree", "add", "--detach", str(path), "HEAD")

    def remove_worktree(self, path: Path) -> bool:
        return self._git("worktree", "remove", "--force", str(path), check=False).ok

    def prune_worktrees(self) -> None:
        self._git("worktree", "prune", check=False)

    def changes_since_head(self) -> TreeChanges:
        """Everything that differs from HEAD, new files included. Stages into this work tree's
        own index; nothing is committed."""
        self._git("add", "--all")
        output = self._git("diff", "--cached", "--no-renames", "--name-status", "-z", "HEAD").stdout
        fields = output.split("\0")
        entries = list(zip(fields[0::2], fields[1::2], strict=False))
        return TreeChanges(
            changed=tuple(path for status, path in entries if status and status != DELETED),
            deleted=tuple(path for status, path in entries if status == DELETED),
        )

    def _git(self, *args: str, check: bool = True) -> CommandResult:
        return self._runner.run(
            "git", "-C", str(self.work_tree), *args, env=NON_INTERACTIVE, check=check
        )
