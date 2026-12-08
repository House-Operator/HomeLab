from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from k3d_ci.cli import main
from k3d_ci.config import CiRef
from k3d_ci.errors import ConfigurationError
from k3d_ci.mirror.builder import MirrorBuilder
from k3d_ci.process import CommandRunner
from k3d_ci.tools.git import TreeChanges

from .conftest import REPO_ROOT, FakeSealer

REF = CiRef.of("ci/k3d/9-9-1")


class RecordingPublisher:
    def __init__(self) -> None:
        self.parent = ""
        self.changes = TreeChanges((), ())
        self.contents: dict[str, str] = {}

    def publish(
        self, ref: CiRef, *, parent: str, headline: str, tree: Path, changes: TreeChanges
    ) -> str:
        self.parent, self.changes = parent, changes
        self.contents = {path: (tree / path).read_text() for path in changes.changed}
        return "c0ffee"


def git_output(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def test_mirror_is_built_from_committed_head_only(
    make_git_repo: Callable[[], Path], runner: CommandRunner
) -> None:
    repo = make_git_repo()
    (repo / "local.env").write_text("TOKEN=never-leaves-this-machine\n")
    (repo / "k8s/apps/auth/dex/values.yaml").write_text("replicaCount: 5\n")  # uncommitted edit
    publisher = RecordingPublisher()
    builder = MirrorBuilder(
        runner=runner,
        repo_root=repo,
        sealer=FakeSealer(),
        cert=repo / "cert.pem",
        ci_ref=REF,
        publisher=publisher,
    )
    assert builder.build() == "c0ffee"
    assert publisher.parent == git_output(repo, "rev-parse", "HEAD").strip()
    assert publisher.changes.deleted == ("k8s/infra/network/cilium/application.yaml",)
    assert set(publisher.changes.changed) == {
        "k8s/clusters/prod/root.yaml",
        "k8s/apps/auth/dex/application.yaml",
        "k8s/apps/auth/dex/values.yaml",
        "k8s/apps/auth/dex/manifests/github-oauth.sealedsecret.yaml",
        "k8s/apps/media/frigate/application.yaml",
    }
    assert publisher.contents["k8s/apps/auth/dex/values.yaml"] == "replicaCount: 1\n"
    assert "never-leaves" not in "".join(publisher.contents.values())
    # The caller's checkout is untouched and the throwaway worktree is gone.
    assert (
        git_output(repo, "status", "--porcelain")
        == " M k8s/apps/auth/dex/values.yaml\n?? local.env\n"
    )
    assert git_output(repo, "worktree", "list").count("\n") == 1


def test_without_a_publisher_nothing_leaves_the_machine(
    make_git_repo: Callable[[], Path], runner: CommandRunner
) -> None:
    repo = make_git_repo()
    builder = MirrorBuilder(
        runner=runner,
        repo_root=repo,
        sealer=FakeSealer(),
        cert=repo / "c",
        ci_ref=REF,
        publisher=None,
    )
    assert builder.build() is None


def test_invalid_branch_names_are_refused(
    make_git_repo: Callable[[], Path], runner: CommandRunner
) -> None:
    repo = make_git_repo()
    builder = MirrorBuilder(
        runner=runner,
        repo_root=repo,
        sealer=FakeSealer(),
        cert=repo / "c",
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
