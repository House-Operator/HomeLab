"""The mirror builder and the CLI, exercised against this repository's own committed HEAD.

Building from the real (signed) HEAD means no test ever creates a commit, and the mirror
under test is the one CI publishes.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from k3d_ci.argocd import SKIP, Application
from k3d_ci.cli import main
from k3d_ci.config import CiRef
from k3d_ci.errors import ConfigurationError
from k3d_ci.mirror.builder import MirrorBuilder
from k3d_ci.mirror.reseal import find_sealed_secret_files
from k3d_ci.process import CommandRunner
from k3d_ci.tools.git import TreeChanges
from k3d_ci.yamlio import parse_documents

from .conftest import REPO_ROOT, FakeSealer

REF = CiRef.of("ci/k3d/9-9-1")
NO_CERT = Path("not-a-certificate")  # FakeSealer never reads it
VAULT_HOOK = "k8s/apps/security/vault/manifests/configure-auth.yaml"


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args], check=True, capture_output=True, text=True
    ).stdout


class RecordingPublisher:
    """Captures what would be published, including every file of the mirror tree."""

    def __init__(self) -> None:
        self.parent = ""
        self.changes = TreeChanges((), ())
        self.tree_files: set[str] = set()
        self.contents: dict[str, str] = {}
        self.sealed_secret_files: set[str] = set()

    def publish(
        self, ref: CiRef, *, parent: str, headline: str, tree: Path, changes: TreeChanges
    ) -> str:
        self.parent, self.changes = parent, changes
        self.tree_files = {
            path.relative_to(tree).as_posix()
            for path in tree.rglob("*")
            if path.is_file() and ".git" not in path.relative_to(tree).parts
        }
        self.contents = {path: (tree / path).read_text() for path in changes.changed}
        self.sealed_secret_files = {
            path.relative_to(tree).as_posix() for path in find_sealed_secret_files(tree)
        }
        return "c0ffee"


def skipped_at_head(path: str) -> bool:
    documents = parse_documents(git("show", f"HEAD:{path}"))
    application = Application.parse(documents[0]) if len(documents) == 1 else None
    return application is not None and application.expectation == SKIP


def test_mirror_is_built_from_the_committed_head_only(runner: CommandRunner) -> None:
    status, worktrees = git("status", "--porcelain"), git("worktree", "list")
    publisher = RecordingPublisher()
    builder = MirrorBuilder(
        runner=runner,
        repo_root=REPO_ROOT,
        sealer=FakeSealer(),
        cert=NO_CERT,
        ci_ref=REF,
        publisher=publisher,
    )
    assert builder.build() == "c0ffee"
    head = set(git("ls-tree", "-r", "--name-only", "HEAD").splitlines())
    assert publisher.parent == git("rev-parse", "HEAD").strip()
    # Only committed files can reach the mirror: no untracked or uncommitted content.
    assert publisher.tree_files <= head
    assert set(publisher.changes.changed) <= head
    # Deletions are exactly the `expect: skip` apps and the prod-only Vault hook.
    assert publisher.changes.deleted
    for path in publisher.changes.deleted:
        assert path == VAULT_HOOK or skipped_at_head(path)
    assert f"targetRevision: {REF.name}" in publisher.contents["k8s/clusters/prod/root.yaml"]
    # Every SealedSecret is re-sealed (only the fake sealer's ciphertext remains).
    for path in publisher.sealed_secret_files & set(publisher.changes.changed):
        assert "AgCIciphertext" in publisher.contents[path]
    # The caller's checkout is untouched and the throwaway worktree is gone.
    assert (git("status", "--porcelain"), git("worktree", "list")) == (status, worktrees)


def test_without_a_publisher_nothing_leaves_the_machine(runner: CommandRunner) -> None:
    builder = MirrorBuilder(
        runner=runner,
        repo_root=REPO_ROOT,
        sealer=FakeSealer(),
        cert=NO_CERT,
        ci_ref=REF,
        publisher=None,
    )
    assert builder.build() is None


def test_invalid_branch_names_are_refused(runner: CommandRunner) -> None:
    builder = MirrorBuilder(
        runner=runner,
        repo_root=REPO_ROOT,
        sealer=FakeSealer(),
        cert=NO_CERT,
        ci_ref=CiRef.of("ci/k3d/bad..name"),
        publisher=None,
    )
    with pytest.raises(ConfigurationError):
        builder.build()


def test_bootstrap_needs_explicit_consent_outside_ci(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert main(["bootstrap"]) == 1
    assert "--push" in capsys.readouterr().out


def test_invalid_environment_is_reported_without_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STABLE_POLLS", "not-a-number-secretish")
    assert main(["validate"]) == 1
    output = capsys.readouterr().out
    assert "STABLE_POLLS" in output
    assert "secretish" not in output
