from __future__ import annotations

from pathlib import Path

from k3d_ci.config import CiRef
from k3d_ci.mirror.patches import (
    DeleteKeys,
    ReplaceGatewayClass,
    RetargetHomelabSources,
    default_patches,
)
from k3d_ci.repository import HomelabRepository
from k3d_ci.yamlio import get_in, load_documents

from .conftest import homelab_tree, write

REF = CiRef.of("ci/k3d/7-1-1")


def test_retarget_points_only_homelab_sources_at_the_mirror(tmp_path: Path) -> None:
    tree = homelab_tree(tmp_path)
    project_before = (tree / "k8s/clusters/prod/project.yaml").read_text()
    RetargetHomelabSources(REF).apply(tree)
    root = (tree / "k8s/clusters/prod/root.yaml").read_text()
    assert "targetRevision: ci/k3d/7-1-1" in root
    assert "# root app-of-apps" in root  # comments survive the rewrite
    chart, values = get_in(
        load_documents(tree / "k8s/apps/auth/dex/application.yaml")[0], "spec", "sources"
    )
    assert chart["targetRevision"] == "0.26.0"  # external chart untouched
    assert values["targetRevision"] == REF.name
    assert (tree / "k8s/clusters/prod/project.yaml").read_text() == project_before


def test_default_patches_make_the_tree_syncable(tmp_path: Path) -> None:
    tree = homelab_tree(tmp_path)
    write(tree, "k8s/apps/security/vault/values.yaml", "server:\n  ha:\n    enabled: true\n")
    write(tree, "k8s/apps/security/vault/manifests/configure-auth.yaml", "kind: Job\n")
    write(
        tree,
        "k8s/apps/security/vault/manifests/httproute.yaml",
        "kind: HTTPRoute\nspec:\n  rules:\n    - backendRefs:\n        - name: vault-active\n"
        "    - backendRefs:\n        - name: vault-ui\n",
    )
    write(
        tree,
        "k8s/infra/network/gateway/manifests/gateway.yaml",
        "kind: Gateway\nspec:\n  gatewayClassName: cilium\n",
    )
    write(tree, "k8s/infra/network/gateway/templates/t.yaml", "gatewayClassName: cilium {{ .x }}\n")
    for patch in default_patches(REF):
        patch.apply(tree)
    vault = load_documents(tree / "k8s/apps/security/vault/values.yaml")[0]
    assert get_in(vault, "server", "dev") == {"enabled": True, "devRootToken": "ci-root"}
    assert get_in(vault, "server", "ha", "enabled") is False
    assert get_in(vault, "server", "standalone", "enabled") is False
    assert not (tree / "k8s/apps/security/vault/manifests/configure-auth.yaml").exists()
    route = load_documents(tree / "k8s/apps/security/vault/manifests/httproute.yaml")[0]
    assert [r["backendRefs"][0]["name"] for r in get_in(route, "spec", "rules")] == [
        "vault-ui",
        "vault-ui",
    ]
    authentik = load_documents(tree / "k8s/apps/auth/authentik/values.yaml")[0]
    assert get_in(authentik, "server", "replicas") == 1
    assert get_in(authentik, "worker", "replicas") == 1
    database = load_documents(tree / "k8s/apps/auth/authentik/manifests-db/cluster.yaml")[0]
    assert get_in(database, "spec", "instances") == 1
    gateway = load_documents(tree / "k8s/infra/network/gateway/manifests/gateway.yaml")[0]
    assert get_in(gateway, "spec", "gatewayClassName") == "nginx"
    assert "cilium {{ .x }}" in (tree / "k8s/infra/network/gateway/templates/t.yaml").read_text()
    remaining = [HomelabRepository(tree).relative(p) for p in HomelabRepository(tree).app_files()]
    assert remaining == [
        "k8s/apps/auth/dex/application.yaml",
        "k8s/apps/media/frigate/application.yaml",  # degraded apps stay in the mirror
    ]


def test_delete_keys_leaves_untouched_files_alone(tmp_path: Path) -> None:
    path = write(tmp_path, "values.yaml", "# keep\nnodeSelector:\n  other: x\n")
    before = path.read_text()
    DeleteKeys("values.yaml", (("nodeSelector", "nvidia.com/gpu.present"),), "gpu").apply(tmp_path)
    assert path.read_text() == before


def test_gateway_swap_ignores_other_classes(tmp_path: Path) -> None:
    path = write(tmp_path, "k8s/g.yaml", "kind: Gateway\nspec:\n  gatewayClassName: istio\n")
    ReplaceGatewayClass().apply(tmp_path)
    assert get_in(load_documents(path)[0], "spec", "gatewayClassName") == "istio"
