from __future__ import annotations

from pathlib import Path

import pytest

from k3d_ci.argocd import AppStatus, LiveApplication
from k3d_ci.config import ARGOCD, SEALING_CONTROLLER, RepoChart, RepoLayout
from k3d_ci.repository import HomelabRepository

from .conftest import REPO_ROOT, homelab_tree, write


def test_app_files_mirror_roots_include_glob(tmp_path: Path) -> None:
    tree = homelab_tree(tmp_path)
    write(tree, "k8s/apps/auth/application.yaml", "kind: Application\n")  # too shallow
    write(tree, "k8s/apps/auth/dex/manifests/application.yaml", "kind: Application\n")  # too deep
    write(tree, "k8s/apps/auth/dex/application-extra.yaml", "kind: Application\n")
    (tree / "k8s/apps/auth/dex/application-link.yaml").symlink_to(
        tree / "k8s/apps/auth/dex/application.yaml"
    )
    repository = HomelabRepository(tree)
    assert [repository.relative(path) for path in repository.app_files()] == [
        "k8s/apps/auth/dex/application-extra.yaml",
        "k8s/apps/auth/dex/application.yaml",
        "k8s/apps/media/frigate/application.yaml",
        "k8s/infra/network/cilium/application.yaml",
    ]


def test_expected_applications_skip_only_expect_skip(tmp_path: Path) -> None:
    tree = homelab_tree(tmp_path)
    write(
        tree,
        "k8s/apps/auth/dex/application-family.yaml",
        "kind: Application\nmetadata: {name: a}\n---\nkind: Application\nmetadata: {name: b}\n",
    )
    assert HomelabRepository(tree).expected_application_names() == ["a", "b", "dex", "frigate"]


def test_chart_version_reads_any_source_as_text(tmp_path: Path) -> None:
    tree = homelab_tree(tmp_path)
    app = write(
        tree,
        "k8s/infra/x/y/application.yaml",
        "kind: Application\nspec:\n  source:\n    chart: y\n    targetRevision: 1.2\n",
    )
    repository = HomelabRepository(tree)
    assert repository.chart_version(tree / "k8s/apps/auth/dex/application.yaml", "dex") == "0.26.0"
    assert repository.chart_version(app, "y") == "1.2"
    assert repository.chart_version(app, "missing") is None


@pytest.mark.parametrize("pinned", [SEALING_CONTROLLER, ARGOCD], ids=["sealed-secrets", "argocd"])
def test_the_real_repo_pins_the_bootstrap_charts(pinned: RepoChart) -> None:
    layout = RepoLayout(REPO_ROOT)
    app_file = layout.controller_unit(pinned.unit) / "application.yaml"
    version = HomelabRepository(REPO_ROOT).chart_version(app_file, pinned.chart)
    assert version
    assert all(path.is_file() for path in pinned.at_version(layout, version).values_files)


def _app(
    sync: str, health: str, phase: str = "", conditions: tuple[str, ...] = ()
) -> dict[str, object]:
    return {
        "metadata": {"name": "app"},
        "status": {
            "sync": {"status": sync},
            "health": {"status": health},
            "operationState": {"phase": phase} if phase else None,
            "conditions": [{"type": c, "message": "m"} for c in conditions],
        },
    }


@pytest.mark.parametrize(
    ("resource", "passes"),
    [
        (_app("Synced", "Healthy"), True),
        (_app("Synced", "Healthy", "Succeeded"), True),
        (_app("Synced", "Healthy", "Running"), False),
        (_app("Synced", "Healthy", conditions=("ComparisonError",)), False),
        (_app("Synced", "Healthy", conditions=("SyncWarning",)), True),
        (_app("OutOfSync", "Healthy"), False),
        (_app("Synced", "Progressing"), False),
    ],
)
def test_gate_requires_synced_healthy_and_no_errors(
    resource: dict[str, object], passes: bool
) -> None:
    live = LiveApplication.of(resource)
    assert live is not None
    assert live.status.passes is passes


def test_live_application_tolerates_missing_status() -> None:
    live = LiveApplication.of(
        {
            "metadata": {"name": "x", "annotations": {"k3d-validate.homelab/expect": "degraded"}},
            "status": None,
        }
    )
    assert live is not None
    assert live.status == AppStatus(sync="?", health="?")
    assert not live.gated
    assert LiveApplication.of({"metadata": {}}) is None
