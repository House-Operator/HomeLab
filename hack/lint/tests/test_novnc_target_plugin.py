"""The websockify token plugin in k8s/apps/home/novnc/manifests/configmap.yaml (noVNC dials whatever host the user types).

The plugin is extracted from the ConfigMap, so the test runs exactly the text that is deployed. It pins the guard rails: valid
IPv4/host syntax only, ports 5900-5999, no loopback/link-local/cluster addresses (also when a NAME resolves to one), and the
connection goes to the IP that was checked.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIGMAP = ROOT / "k8s/apps/home/novnc/manifests/configmap.yaml"
DEPLOYMENT = ROOT / "k8s/apps/home/novnc/manifests/deployment.yaml"
NETWORKPOLICY = ROOT / "k8s/apps/home/novnc/manifests/networkpolicy.yaml"


def _data() -> dict[str, str]:
    return yaml.safe_load(CONFIGMAP.read_text())["data"]


@pytest.fixture(scope="module")
def plugin_module(tmp_path_factory: pytest.TempPathFactory):
    path = tmp_path_factory.mktemp("novnc") / "target_plugin.py"
    path.write_text(_data()["target_plugin.py"])
    spec = importlib.util.spec_from_file_location("target_plugin", path)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["target_plugin"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Fake name resolution: {name: ip}."""
    table: dict[str, str] = {}

    def fake(host: str, port: int, *_: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        if host in table:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[host], port))]
        if host.replace(".", "").isdigit():  # a literal address resolves to itself
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))]
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return table


@pytest.fixture
def plugin(plugin_module, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("NOVNC_ALLOWED_PORTS", "5900-5999")
    monkeypatch.setenv("NOVNC_BLOCKED_NETWORKS", "10.244.0.0/16,10.96.0.0/12")
    return plugin_module.AnyTarget(None)


def test_an_ip_address_and_a_port_are_dialled_as_given(plugin) -> None:
    assert plugin.lookup("10.10.4.127:5901") == ("10.10.4.127", 5901)


def test_the_port_defaults_to_5900(plugin) -> None:
    assert plugin.lookup("192.168.1.5") == ("192.168.1.5", 5900)


def test_a_name_is_resolved_here_and_the_checked_ip_is_returned(plugin, dns: dict[str, str]) -> None:
    dns["ubuntu.lan"] = "10.10.4.127"
    assert plugin.lookup("ubuntu.lan:5901") == ("10.10.4.127", 5901)
    dns["short"] = "10.10.4.9"
    assert plugin.lookup(" short ") == ("10.10.4.9", 5900)


@pytest.mark.parametrize(
    "token",
    [
        "", ":5901", "host:", "host:5901:1", "a b", "host/../x", "host;rm", "-bad.lan", "bad-.lan", "a..b", "ho_st",
        "[::1]:5901", "http://x:5901", "x" * 254, "user@host", "host:99999999", "host:abc",
    ],
)
def test_malformed_targets_are_refused(plugin, dns: dict[str, str], token: str) -> None:
    dns["host"] = "10.10.4.1"
    assert plugin.lookup(token) is None


@pytest.mark.parametrize("port", [0, 22, 80, 443, 5899, 6000, 6080, 65535])
def test_only_vnc_ports_are_allowed(plugin, port: int) -> None:
    assert plugin.lookup(f"10.10.4.127:{port}") is None


@pytest.mark.parametrize("port", [5900, 5901, 5999])
def test_the_edges_of_the_vnc_range_are_allowed(plugin, port: int) -> None:
    assert plugin.lookup(f"10.10.4.127:{port}") == ("10.10.4.127", port)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "127.1.2.3", "0.0.0.0", "169.254.169.254", "224.0.0.1", "240.0.0.1", "10.244.2.82", "10.96.0.1", "10.111.0.5"],
)
def test_loopback_link_local_and_cluster_addresses_are_refused(plugin, address: str) -> None:
    assert plugin.lookup(f"{address}:5901") is None


def test_a_name_that_resolves_to_a_forbidden_address_is_refused(plugin, dns: dict[str, str]) -> None:
    dns["evil.example"] = "10.96.0.1"
    dns["local.example"] = "127.0.0.1"
    assert plugin.lookup("evil.example:5901") is None
    assert plugin.lookup("local.example:5901") is None


def test_a_name_that_does_not_resolve_is_refused(plugin, dns: dict[str, str]) -> None:
    assert plugin.lookup("nowhere.lan:5901") is None


def test_the_limits_come_from_the_environment(plugin_module, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVNC_ALLOWED_PORTS", "5900,6080-6081")
    monkeypatch.setenv("NOVNC_BLOCKED_NETWORKS", "192.168.0.0/16")
    strict = plugin_module.AnyTarget(None)
    assert strict.lookup("10.0.0.1:6081") == ("10.0.0.1", 6081)
    assert strict.lookup("10.0.0.1:5901") is None
    assert strict.lookup("192.168.1.1:5900") is None


def test_the_deployment_and_policy_use_the_same_limits_as_the_plugin() -> None:
    deployment = next(d for d in yaml.safe_load_all(DEPLOYMENT.read_text()) if d and d["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item["value"] for item in container["env"]}
    assert "--token-plugin" in container["args"]
    assert "target_plugin.AnyTarget" in container["args"]
    assert env["PYTHONPATH"] == "/opt/novnc-target"
    assert env["NOVNC_ALLOWED_PORTS"] == "5900-5999"
    policy = next(p for p in yaml.safe_load_all(NETWORKPOLICY.read_text()) if p and p["kind"] == "NetworkPolicy")
    assert "Egress" in policy["spec"]["policyTypes"]
    vnc = next(rule for rule in policy["spec"]["egress"] if "ipBlock" in rule["to"][0])
    assert (vnc["ports"][0]["port"], vnc["ports"][0]["endPort"]) == (5900, 5999)
    assert set(env["NOVNC_BLOCKED_NETWORKS"].split(",")) == set(vnc["to"][0]["ipBlock"]["except"])


def test_the_connect_page_builds_the_websockify_token_path() -> None:
    page = _data()["index.html"]
    assert '"websockify?" + new URLSearchParams({ token: target })' in page
    assert "encodeURIComponent(websocket)" in page
    assert "vnc.html?autoconnect=1" in page
    assert 'min="5900" max="5999"' in page
