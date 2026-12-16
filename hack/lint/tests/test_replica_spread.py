"""Two replicas must run on two different workers, and stay that way across a rolling update.

A soft rule (preferred anti-affinity / ScheduleAnyway) only nudges the scheduler's score; on 2026-12-16 every rollout put both new replicas on
the same node. The hard rule counts the new revision only (`matchLabelKeys: pod-template-hash`) and ignores tainted/cordoned nodes
(`nodeTaintsPolicy: Honor`), so one worker down still schedules both replicas on the other.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def assert_hard(rule: dict[str, Any], where: str) -> None:
    assert rule["topologyKey"] == "kubernetes.io/hostname", where
    assert rule["whenUnsatisfiable"] == "DoNotSchedule", where
    assert rule["maxSkew"] == 1, where
    assert rule["nodeTaintsPolicy"] == "Honor", where
    assert rule["matchLabelKeys"] == ["pod-template-hash"], where


@pytest.mark.parametrize(("file", "name"), [("deployment.yaml", "cloudflared-cf4"), ("cloudflared-mgmt.yaml", "cloudflared-cf6")])
def test_cloudflared_replicas_are_spread_hard(file: str, name: str) -> None:
    (deploy,) = [d for d in yaml.safe_load_all((ROOT / "k8s/infra/network/cloudflared/manifests" / file).read_text()) if d and d["kind"] == "Deployment"]
    spec = deploy["spec"]["template"]["spec"]
    (rule,) = spec["topologySpreadConstraints"]
    assert_hard(rule, name)
    assert rule["labelSelector"]["matchLabels"] == {"app.kubernetes.io/name": name}
    assert "affinity" not in spec, "the soft anti-affinity it replaced"


def test_metrics_server_replicas_are_spread_hard() -> None:
    values = yaml.safe_load((ROOT / "k8s/infra/monitoring/metrics-server/values.yaml").read_text())
    (rule,) = values["topologySpreadConstraints"]
    assert_hard(rule, "metrics-server")
    assert "affinity" not in values


@pytest.mark.parametrize("component", ["server", "worker"])
def test_authentik_replicas_are_spread_hard_per_component(component: str) -> None:
    values = yaml.safe_load((ROOT / "k8s/apps/auth/authentik/values.yaml").read_text())
    (rule,) = values[component]["topologySpreadConstraints"]
    assert_hard(rule, f"authentik-{component}")
    # one selector per component: server and worker pods share app.kubernetes.io/name and must not be counted together
    assert rule["labelSelector"]["matchLabels"]["app.kubernetes.io/component"] == component
    assert "topologySpreadConstraints" not in values.get("global", {})


@pytest.mark.parametrize("path", [("controller",), ("webhook",)])
def test_cert_manager_replicas_are_spread_hard(path: tuple[str, ...]) -> None:
    values = yaml.safe_load((ROOT / "k8s/infra/controllers/cert-manager/values.yaml").read_text())
    section = values["webhook"] if path == ("webhook",) else values
    (rule,) = section["topologySpreadConstraints"]
    assert_hard(rule, f"cert-manager {path[0]}")
    assert rule["labelSelector"]["matchLabels"]["app.kubernetes.io/component"] == path[0]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_flaresolverr_still_spread() -> None:
    out = subprocess.run(["helm", "template", "x", str(ROOT / "k8s/apps/media/media-stack")], capture_output=True, text=True, check=True).stdout  # noqa: S603, S607
    (deploy,) = [d for d in yaml.safe_load_all(out) if d and d["kind"] == "Deployment" and d["metadata"]["name"] == "flaresolverr"]
    assert deploy["spec"]["template"]["spec"]["topologySpreadConstraints"][0]["whenUnsatisfiable"] == "DoNotSchedule"
