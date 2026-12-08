"""Shared fixtures: throwaway git repositories, fixture manifests and fakes for external tools."""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from k3d_ci.process import CommandRunner

REPO_ROOT = Path(__file__).resolve().parents[3]
HOMELAB = "https://github.com/House-Operator/HomeLab.git"

ROOT_APP = f"""
# root app-of-apps (this comment must survive a rewrite)
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: root
spec:
  source:
    repoURL: {HOMELAB}
    targetRevision: main
    path: k8s
"""
PROJECT = """
apiVersion: argoproj.io/v1alpha1
kind: AppProject
metadata:
  name: homelab
spec:
  sourceRepos: ["*"]
"""
DEX_APP = f"""
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: dex
spec:
  sources:
    - repoURL: https://charts.dexidp.io
      chart: dex
      targetRevision: 0.26.0
      helm:
        valueFiles:
          - $values/k8s/apps/auth/dex/values.yaml
    - repoURL: {HOMELAB}  # the values ref
      targetRevision: main
      ref: values
"""
CILIUM_APP = f"""
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: cilium
  annotations:
    k3d-validate.homelab/expect: skip
spec:
  source:
    repoURL: {HOMELAB}
    targetRevision: main
    path: k8s/infra/network/cilium/manifests
"""
FRIGATE_APP = f"""
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: frigate
  annotations:
    k3d-validate.homelab/expect: degraded
spec:
  source:
    repoURL: {HOMELAB}
    targetRevision: main
    path: k8s/apps/media/frigate
"""
SEALED_SECRET = """
apiVersion: v1
kind: Namespace
metadata:
  name: dex
---
apiVersion: bitnami.com/v1alpha1
kind: SealedSecret
metadata:
  name: github-oauth
  namespace: dex
spec:
  encryptedData:
    client-id: AgB0prodciphertext
    config.yaml: AgB1prodciphertext
  template:
    metadata:
      labels:
        app: dex
    type: Opaque
"""


def write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return path


def homelab_tree(root: Path) -> Path:
    """A miniature HomeLab tree with every shape the mirror patches care about."""
    write(root, "k8s/clusters/prod/root.yaml", ROOT_APP)
    write(root, "k8s/clusters/prod/project.yaml", PROJECT)
    write(root, "k8s/apps/auth/dex/application.yaml", DEX_APP)
    write(root, "k8s/apps/auth/dex/values.yaml", "replicaCount: 2\n")
    write(root, "k8s/apps/auth/dex/manifests/github-oauth.sealedsecret.yaml", SEALED_SECRET)
    write(root, "k8s/infra/network/cilium/application.yaml", CILIUM_APP)
    write(root, "k8s/apps/media/frigate/application.yaml", FRIGATE_APP)
    return root


@pytest.fixture
def runner() -> CommandRunner:
    return CommandRunner(os.environ)


@pytest.fixture
def make_git_repo(tmp_path: Path) -> Callable[[], Path]:
    """A committed throwaway repository holding `homelab_tree` (local only, never pushed)."""

    def make() -> Path:
        repo = homelab_tree(tmp_path / "repo")
        git = ["git", "-C", str(repo)]
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
        # Signing is off only for this local fixture so tests never need a key or prompt.
        subprocess.run([*git, "init", "--quiet", "--initial-branch=main"], check=True)
        subprocess.run([*git, "add", "--all"], check=True)
        subprocess.run(
            [*git, *identity, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "init"],
            check=True,
        )
        return repo

    return make


class FakeSealer:
    """Stands in for kubeseal: records each manifest and returns a recognizable SealedSecret."""

    def __init__(self) -> None:
        self.manifests: list[dict[str, object]] = []

    def seal(self, secret_manifest: str, cert: Path) -> str:
        manifest = json.loads(secret_manifest)
        self.manifests.append(manifest)
        metadata = manifest["metadata"]
        keys = "".join(f"    {key}: AgCIciphertext\n" for key in manifest["stringData"])
        return (
            "apiVersion: bitnami.com/v1alpha1\nkind: SealedSecret\nmetadata:\n"
            f"  name: {metadata['name']}\n  namespace: {metadata['namespace']}\n"
            f"spec:\n  encryptedData:\n{keys}"
        )
