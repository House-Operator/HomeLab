"""Every CloudNativePG Cluster in the repo must keep its instances over both workers, never all on one node.

`podAntiAffinityType: preferred` (the CNPG default) lets the scheduler put the replica next to the primary whenever the other worker is full
or drained; on 2026-12-16 all three clusters ended up with both instances on one node, which protects against nothing.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def helm(chart: Path, *args: str) -> str:
    return subprocess.run(["helm", "template", "x", str(chart), *args], capture_output=True, text=True, check=True).stdout  # noqa: S603, S607


CNPG_API_VERSIONS = {"postgresql.cnpg.io/v1"}


def clusters(text: str) -> list[dict]:
    return [d for d in yaml.safe_load_all(text) if d and d.get("kind") == "Cluster" and d.get("apiVersion") in CNPG_API_VERSIONS]


def assert_spread(cluster: dict, where: str) -> None:
    spec = cluster["spec"]
    name = cluster["metadata"]["name"]
    affinity = spec.get("affinity", {})
    if spec["instances"] == 2:  # noqa: PLR2004
        assert affinity.get("podAntiAffinityType") == "required", where  # primary and replica on different workers
        return
    # 3+ instances on 2 workers: `required` anti-affinity could never place the third, so a hard spread rule (2 + 1) replaces it
    assert affinity.get("enablePodAntiAffinity") is False, where
    (rule,) = spec["topologySpreadConstraints"]
    assert (rule["topologyKey"], rule["whenUnsatisfiable"], rule["maxSkew"]) == ("kubernetes.io/hostname", "DoNotSchedule", 1), where
    assert rule["nodeTaintsPolicy"] == "Honor", where
    assert rule["labelSelector"]["matchLabels"] == {"cnpg.io/cluster": name}, where


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_chart_clusters_spread_over_the_workers() -> None:
    found = []
    for chart, extra in [(ROOT / "k8s/apps/media/media-stack", []), (ROOT / "k8s/apps/home/home-assistant", ["--set", "database.enabled=true"])]:
        for cluster in clusters(helm(chart, *extra)):
            found.append(cluster["metadata"]["name"])
            assert cluster["spec"]["instances"] >= 2, cluster["metadata"]["name"]  # noqa: PLR2004
            assert_spread(cluster, cluster["metadata"]["name"])
    assert len(found) == 2, found  # noqa: PLR2004


def test_plain_manifest_clusters_spread_over_the_workers() -> None:
    found = []
    for path in sorted((ROOT / "k8s").rglob("*.yaml")):
        if "templates" in path.parts:
            continue
        text = path.read_text()
        if not re.search(r"^kind: Cluster$", text, re.MULTILINE):
            continue
        for cluster in clusters(text):
            found.append(path)
            assert cluster["spec"]["instances"] >= 2, str(path)  # noqa: PLR2004
            assert_spread(cluster, str(path))
    assert found, "the authentik cluster manifest was not found"


def test_the_three_clusters_run_three_instances() -> None:
    """The owner asked for a second replica each (2026-12-17): primary + two replicas, 2 + 1 over the two workers."""
    authentik = next(c for p in (ROOT / "k8s/apps/auth/authentik/manifests-db").glob("*.yaml") for c in clusters(p.read_text()))
    assert authentik["spec"]["instances"] == 3  # noqa: PLR2004
    if shutil.which("helm"):
        names = {
            c["metadata"]["name"]: c["spec"]["instances"]
            for chart, extra in [(ROOT / "k8s/apps/media/media-stack", []), (ROOT / "k8s/apps/home/home-assistant", ["--set", "database.enabled=true"])]
            for c in clusters(helm(chart, *extra))
        }
        assert set(names.values()) == {3}, names
