"""Every CloudNativePG Cluster in the repo must keep primary and replica on different nodes.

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


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_chart_clusters_use_required_anti_affinity() -> None:
    found = []
    for chart, extra in [(ROOT / "k8s/apps/media/media-stack", []), (ROOT / "k8s/apps/home/home-assistant", ["--set", "database.enabled=true"])]:
        for cluster in clusters(helm(chart, *extra)):
            found.append(cluster["metadata"]["name"])
            assert cluster["spec"]["affinity"]["podAntiAffinityType"] == "required", cluster["metadata"]["name"]
    assert len(found) == 2, found


def test_plain_manifest_clusters_use_required_anti_affinity() -> None:
    found = []
    for path in sorted((ROOT / "k8s").rglob("*.yaml")):
        if "templates" in path.parts:
            continue
        text = path.read_text()
        if not re.search(r"^kind: Cluster$", text, re.MULTILINE):
            continue
        for cluster in clusters(text):
            found.append(path)
            assert cluster["spec"]["affinity"]["podAntiAffinityType"] == "required", f"{path}: {cluster['metadata']['name']}"
    assert found, "the authentik cluster manifest was not found"
