"""Build the CI mirror: committed HEAD + re-sealed mock secrets + git-content patches, published
as ONE commit that GitHub creates and signs.

The tree is prepared in a throwaway `git worktree` of the committed HEAD: the caller's checkout
is never switched or modified, and uncommitted or untracked files (a local .env or key) can
never reach the mirror. Nothing is committed locally; the changed files are handed to a
`MirrorPublisher`, by default GitHub's `createCommitOnBranch`, which signs the commit, so the
repo's signed-commit policy holds without signing keys or git credentials on the runner.
"""

from __future__ import annotations

import shutil
import tempfile
from abc import abstractmethod
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from k3d_ci.config import CiRef
from k3d_ci.console import log
from k3d_ci.errors import ConfigurationError
from k3d_ci.github import FileChanges, GitHubClient
from k3d_ci.mirror.patches import MirrorPatch, default_patches
from k3d_ci.mirror.reseal import SealedSecretResealer, Sealer
from k3d_ci.process import CommandRunner
from k3d_ci.tools.git import Git, TreeChanges


class MirrorPublisher(Protocol):
    @abstractmethod
    def publish(
        self, ref: CiRef, *, parent: str, headline: str, tree: Path, changes: TreeChanges
    ) -> str:
        """Publish `changes` (files of `tree`) on top of `parent`; returns the commit id."""


class GitHubPublisher:
    """Points the branch at `parent`, then adds the changes as one GitHub-signed commit."""

    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def publish(
        self, ref: CiRef, *, parent: str, headline: str, tree: Path, changes: TreeChanges
    ) -> str:
        files = FileChanges.from_tree(tree, changed=changes.changed, deleted=changes.deleted)
        self._client.set_branch(ref, parent)
        return self._client.commit_files(ref, parent=parent, headline=headline, changes=files)


@contextmanager
def detached_worktree(git: Git, *, keep: bool = False) -> Generator[Path]:
    """A private (0700) temporary worktree of `git`'s committed HEAD."""
    path = Path(tempfile.mkdtemp(prefix="k3d-mirror."))
    try:
        git.add_detached_worktree(path)
        yield path
    finally:
        if keep:
            log.info("mirror: worktree kept at %s (remove with `git worktree remove`)", path)
        elif not git.remove_worktree(path):
            shutil.rmtree(path, ignore_errors=True)
            git.prune_worktrees()


class MirrorBuilder:
    def __init__(
        self,
        *,
        runner: CommandRunner,
        repo_root: Path,
        sealer: Sealer,
        cert: Path,
        ci_ref: CiRef,
        publisher: MirrorPublisher | None,
        patches: Sequence[MirrorPatch] | None = None,
        keep_worktree: bool = False,
    ) -> None:
        self._runner = runner
        self._repo_root = repo_root
        self._sealer = sealer
        self._cert = cert
        self._ci_ref = ci_ref
        self._publisher = publisher
        self._patches = default_patches(ci_ref) if patches is None else tuple(patches)
        self._keep_worktree = keep_worktree

    def build(self) -> str | None:
        """Prepare the mirror and publish it; returns the commit id (None if not published)."""
        source = Git(self._runner, self._repo_root)
        if not source.is_valid_branch(self._ci_ref):
            raise ConfigurationError(f"invalid branch name {self._ci_ref.name!r}")
        parent = source.head()
        with detached_worktree(source, keep=self._keep_worktree) as tree:
            log.info("mirror: building %s from %s in %s", self._ci_ref.name, parent[:12], tree)
            SealedSecretResealer(self._sealer, self._cert).reseal_tree(tree)
            for patch in self._patches:
                patch.apply(tree)
            changes = Git(self._runner, tree).changes_since_head()
            log.info(
                "mirror: %d changed and %d deleted file(s)",
                len(changes.changed),
                len(changes.deleted),
            )
            if self._publisher is None:
                log.info("mirror: NOT published (pass --push to publish it)")
                return None
            commit = self._publisher.publish(
                self._ci_ref,
                parent=parent,
                headline=f"ci(k3d): mirror for validation ({self._ci_ref.name})",
                tree=tree,
                changes=changes,
            )
            log.info(
                "mirror: published %s as GitHub-signed commit %s", self._ci_ref.name, commit[:12]
            )
            return commit
