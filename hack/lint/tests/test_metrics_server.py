"""Metrics API (metrics-server), the kubelet serving-certificate approver and the Talos setting that connects them.

metrics-server verifies the kubelets' TLS certificates (no --kubelet-insecure-tls); that only works when the kubelets get their
serving certificates from the cluster CA (Talos serverTLSBootstrap) and something approves those requests.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "k8s/infra/monitoring/metrics-server"
APPROVER = ROOT / "k8s/infra/controllers/kubelet-serving-cert-approver"
MONITORING_CONFIG = ROOT / "k8s/infra/monitoring/monitoring-config/manifests"
TALOS_COMMON = ROOT / "tofu/modules/talos-cluster/machine-config/common.yaml.tftpl"
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text())


def approver_docs() -> list[dict[str, Any]]:
    return [d for p in sorted((APPROVER / "manifests").glob("*.yaml")) for d in yaml.safe_load_all(p.read_text()) if d]


def test_every_talos_node_asks_the_cluster_ca_for_its_kubelet_serving_certificate() -> None:
    text = TALOS_COMMON.read_text()
    documents = [d for d in text.split("\n---\n") if "kind: KubeletConfig" in d]
    assert len(documents) == 1, "common.yaml.tftpl feeds control planes, workers and GPU nodes alike"
    assert load_document(documents[0])["config"] == {"serverTLSBootstrap": True}


def load_document(document: str) -> dict[str, Any]:
    return yaml.safe_load(document)


def test_metrics_server_verifies_the_kubelets_and_survives_a_node_drain() -> None:
    values = load(SERVER / "values.yaml")
    args = values["defaultArgs"] + values.get("args", [])
    assert not any("insecure" in a for a in args), "the kubelets' certificates are verified; the approver app makes that possible"
    assert "--kubelet-use-node-status-port" in args and any(a.startswith("--kubelet-preferred-address-types=InternalIP") for a in args)
    assert values["replicas"] >= 2 and values["podDisruptionBudget"] == {"enabled": True, "minAvailable": 1}
    assert DIGEST.search(values["image"]["tag"]) and "renovate: depName=registry.k8s.io/metrics-server/metrics-server" in (SERVER / "values.yaml").read_text()
    assert values["metrics"]["enabled"] and values["serviceMonitor"]["enabled"]


def test_metrics_server_application_follows_the_prometheus_stack_and_the_approver() -> None:
    server, approver = load(SERVER / "application.yaml"), load(APPROVER / "application.yaml")
    wave = lambda app: int(app["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])  # noqa: E731
    stack = load(ROOT / "k8s/infra/monitoring/kube-prometheus-stack/application.yaml")
    assert wave(approver) < wave(stack) < wave(server), "the ServiceMonitor CRD comes with the stack; the approver must run before kubelets ask"
    assert server["spec"]["destination"]["namespace"] == "kube-system"
    assert server["metadata"]["annotations"]["k3d-validate.homelab/expect"] == "degraded", "k3d has no approver and no signed kubelet certificates"


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_the_chart_renders_with_our_values_and_the_pinned_image() -> None:
    app = load(SERVER / "application.yaml")
    chart = app["spec"]["sources"][0]
    assert chart["chart"] == "metrics-server" and re.fullmatch(r"\d+\.\d+\.\d+", chart["targetRevision"])
    values = load(SERVER / "values.yaml")
    out = subprocess.run(
        ["helm", "template", "metrics-server", "metrics-server", "--repo", chart["repoURL"], "--version", chart["targetRevision"], "-n", "kube-system", "-f", str(SERVER / "values.yaml")],
        check=True, capture_output=True, text=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == f"{values['image']['repository']}:{values['image']['tag']}"
    assert {"Deployment", "Service", "APIService", "ServiceMonitor", "PodDisruptionBudget"} <= {d["kind"] for d in docs}


def test_the_approver_may_only_approve_kubelet_serving_requests_and_runs_restricted() -> None:
    docs = approver_docs()
    (namespace,) = [d for d in docs if d["kind"] == "Namespace"]
    assert namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    signers = [r for d in docs if d["kind"] == "ClusterRole" for r in d["rules"] if r["resources"] == ["signers"]]
    assert signers == [{"apiGroups": ["certificates.k8s.io"], "resources": ["signers"], "resourceNames": ["kubernetes.io/kubelet-serving"], "verbs": ["approve"]}]
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    spec = deployment["spec"]["template"]["spec"]
    container = spec["containers"][0]
    assert DIGEST.search(container["image"]) and container["securityContext"]["readOnlyRootFilesystem"] and container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert spec["securityContext"]["runAsNonRoot"] and container["resources"]["limits"]["memory"]
    assert deployment["metadata"]["namespace"] == namespace["metadata"]["name"] == load(APPROVER / "application.yaml")["spec"]["destination"]["namespace"]


def test_dashboard_and_alerts_of_the_metrics_api() -> None:
    dashboard = load(MONITORING_CONFIG / "metrics-server-dashboard.configmap.yaml")
    assert dashboard["metadata"]["labels"] == {"grafana_dashboard": "1"} and dashboard["metadata"]["namespace"] == "monitoring"
    model = json.loads(dashboard["data"]["metrics-server.json"])
    assert model["uid"] == "metrics-server" and len(model["panels"]) > 10
    assert all(p["datasource"]["uid"] == "prometheus" for p in model["panels"])
    assert len({p["id"] for p in model["panels"]}) == len(model["panels"])
    queries = " ".join(t["expr"] for p in model["panels"] for t in p["targets"])
    for metric in ("metrics_server_kubelet_request_total", "metrics_server_kubelet_last_request_time_seconds", "metrics_server_manager_tick_duration_seconds_bucket", "kube_certificatesigningrequest_cert_length"):
        assert metric in queries, metric
    rules = load(MONITORING_CONFIG / "metrics-server-rules.yaml")
    alerts = {r["alert"] for g in rules["spec"]["groups"] for r in g["rules"]}
    assert alerts == {"MetricsServerDown", "MetricsServerKubeletScrapeFailing", "KubeletServingCertificateRequestPending"}
