"""stremio (k8s/apps/media/stremio): the chart renders what the bootstrap and the Gateway expect, and the bootstrap converges."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml

UNIT = Path(__file__).resolve().parents[3] / "k8s/apps/media/stremio"
spec = importlib.util.spec_from_file_location("stremio_bootstrap", UNIT / "files/stremio_bootstrap.py")
assert spec and spec.loader
sb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sb)

needs_helm = pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")


def render() -> list[dict[str, Any]]:
    out = subprocess.run(["helm", "template", "stremio", str(UNIT), "-n", "stremio"], check=True, capture_output=True, text=True).stdout  # noqa: S603,S607
    return [d for d in yaml.safe_load_all(out) if d]


def by_kind(docs: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [d for d in docs if d["kind"] == kind]


@needs_helm
def test_the_server_is_one_pinned_pod_on_one_volume_reachable_only_through_the_gateway() -> None:
    docs = render()
    (dep,) = by_kind(docs, "Deployment")
    assert dep["spec"]["strategy"]["type"] == "Recreate" and dep["spec"]["replicas"] == 1
    container = dep["spec"]["template"]["spec"]["containers"][0]
    assert "@sha256:" in container["image"], "images are pinned by digest (Renovate keeps tag and digest together)"
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    (policy,) = by_kind(docs, "CiliumNetworkPolicy")
    sources = [(r.get("fromEntities"), r.get("fromEndpoints")) for r in policy["spec"]["ingress"]]
    assert sources == [(["ingress", "world", "host", "remote-node"], None), (None, [{"matchLabels": {"app": "stremio-bootstrap"}}])], "gateway, LAN and the bootstrap only"
    assert all(r["toPorts"][0]["ports"] == [{"port": "11470", "protocol": "TCP"}] for r in policy["spec"]["ingress"]), "one port"


@needs_helm
def test_the_plain_http_lan_address_comes_from_the_lb_pool_and_is_not_shared_with_another_service() -> None:
    (lan,) = [d for d in by_kind(render(), "Service") if d["metadata"]["name"] == "stremio-lan"]
    ip = lan["metadata"]["annotations"]["io.cilium/lb-ipam-ips"]
    assert lan["spec"]["type"] == "LoadBalancer" and lan["spec"]["ports"][0]["port"] == 11470
    assert ip.startswith("10.10.4.") and 60 < int(ip.rsplit(".", 1)[1]) <= 90, "Cilium LB-IPAM pool 10.10.4.60-.90 (.60 is the gateway)"
    elsewhere = [p for p in UNIT.parents[2].rglob("*.yaml") if UNIT not in p.parents and re.search(rf"{re.escape(ip)}(?!\d)", p.read_text())]
    assert not elsewhere, f"{ip} is already used in {elsewhere}"


@needs_helm
def test_the_bootstrap_config_carries_the_settings_and_the_three_addons_with_torrentios_configuration_in_its_url() -> None:
    docs = render()
    (cm,) = [d for d in by_kind(docs, "ConfigMap") if d["metadata"]["name"] == "stremio-bootstrap"]
    cfg = json.loads(cm["data"]["bootstrap.json"])
    assert cfg["server"]["url"] == "http://stremio:11470"
    assert cfg["server"]["settings"]["cacheSize"] == 10737418240
    cinemeta, subs, torrentio = cfg["addons"]
    assert cinemeta.endswith("/manifest.json") and subs.endswith("/manifest.json")
    assert torrentio.startswith("https://torrentio.strem.fun/providers=") and torrentio.endswith("/manifest.json")
    assert "|sort=seeders|" in torrentio and "language=bulgarian" in torrentio and "qualityfilter=scr,cam,unknown" in torrentio
    assert cm["data"]["stremio_bootstrap.py"].strip() == (UNIT / "files/stremio_bootstrap.py").read_text().strip()


@needs_helm
def test_the_bootstrap_runs_after_every_sync_and_on_a_schedule_and_the_account_secret_is_optional() -> None:
    docs = render()
    (job,) = by_kind(docs, "Job")
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PostSync"
    (cron,) = by_kind(docs, "CronJob")
    pods = [job["spec"]["template"]["spec"], cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]]
    for pod in pods:
        env = {e["name"]: e for e in pod["containers"][0]["env"]}
        for key in ("STREMIO_EMAIL", "STREMIO_PASSWORD"):
            ref = env[key]["valueFrom"]["secretKeyRef"]
            assert ref["name"] == "stremio-account" and ref["optional"] is True
        assert pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    soft = [{e["name"] for e in p["containers"][0]["env"]} for p in pods]
    assert "BOOTSTRAP_SOFT" in soft[0] and "BOOTSTRAP_SOFT" not in soft[1], "only the sync hook is soft"
    for template in (job["spec"]["template"], cron["spec"]["jobTemplate"]["spec"]["template"]):
        assert template["metadata"]["labels"]["app"] == "stremio-bootstrap", "the network policy admits this label"


def test_the_registry_exposes_stremio_on_the_lan_only() -> None:
    entries = yaml.safe_load((UNIT.parents[3] / "access/exposure.yaml").read_text())["entries"]
    entry = entries["stremio"]
    assert (entry["namespace"], entry["service"], entry["port"], entry["scope"], entry["lan"]) == ("stremio", "stremio", 11470, "lan", "stremio.lan")


class FakeServer:
    def __init__(self, values: dict[str, Any], apply: bool = True) -> None:
        self.values, self.posts, self.apply = dict(values), [], apply

    def __call__(self, method: str, url: str, body: Any = None, timeout: int = 30) -> Any:
        assert url.endswith("/settings")
        if method == "POST":
            self.posts.append(body)
            if self.apply:
                self.values = dict(body)
            return {"success": True}
        return {"values": dict(self.values), "options": []}


def test_server_settings_are_written_once_whole_and_skipped_when_converged(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer({"cacheSize": 2147483648, "btMaxConnections": 55, "serverVersion": "4.20"})
    monkeypatch.setattr(sb, "request", server)
    assert sb.configure_server("http://s", {"cacheSize": 10, "btMaxConnections": 100, "notAKey": 1}) is True
    assert server.posts == [{"cacheSize": 10, "btMaxConnections": 100, "serverVersion": "4.20"}], "the whole object goes back, unknown keys are dropped"
    assert sb.configure_server("http://s", {"cacheSize": 10, "btMaxConnections": 100}) is True
    assert len(server.posts) == 1, "a converged run writes nothing"


def test_a_setting_the_server_does_not_keep_is_reported_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sb, "request", FakeServer({"cacheSize": 1}, apply=False))
    assert sb.configure_server("http://s", {"cacheSize": 10}) is False


def test_an_unreachable_server_is_a_retry_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_: Any, **__: Any) -> Any:
        raise OSError("refused")

    monkeypatch.setattr(sb, "request", down)
    monkeypatch.setattr(sb.time, "sleep", lambda _: None)
    assert sb.configure_server("http://s", {"cacheSize": 10}) is False


def addon(ident: str, url: str, **flags: bool) -> dict[str, Any]:
    return {"manifest": {"id": ident}, "transportUrl": url, "flags": flags}


def test_addons_are_appended_in_order_and_what_you_installed_yourself_stays() -> None:
    installed = [addon("com.linvo.cinemeta", "https://cinemeta/manifest.json", official=True), addon("mine", "https://mine/manifest.json")]
    fetched = {"https://torrentio/a|x/manifest.json": addon("torrentio", "https://torrentio/a|x/manifest.json")}
    merged, notes = sb.merge_addons(installed, ["https://cinemeta/manifest.json", "https://torrentio/a|x/manifest.json"], fetched.__getitem__)
    assert [a["manifest"]["id"] for a in merged] == ["com.linvo.cinemeta", "mine", "torrentio"]
    assert merged[0]["flags"] == {"official": True}, "an installed addon is not rewritten"
    assert notes == ["added torrentio"]


def test_torrentio_with_another_configuration_is_replaced_where_it_stands() -> None:
    old = addon("torrentio", "https://torrentio/old/manifest.json")
    installed = [addon("a", "https://a/manifest.json"), old, addon("b", "https://b/manifest.json")]
    new = addon("torrentio", "https://torrentio/new/manifest.json")
    merged, notes = sb.merge_addons(installed, ["https://torrentio/new/manifest.json"], lambda _: new)
    assert [a["transportUrl"] for a in merged] == ["https://a/manifest.json", "https://torrentio/new/manifest.json", "https://b/manifest.json"]
    assert notes == ["replaced torrentio"]


def test_a_converged_account_is_not_written_and_every_run_logs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def api(call: str, payload: dict[str, Any]) -> Any:
        calls.append(call)
        if call == "login":
            return {"authKey": "k"}
        if call == "addonCollectionGet":
            return {"addons": [addon("x", "https://x/manifest.json")]}
        return {}

    monkeypatch.setattr(sb, "api", api)
    assert sb.configure_account("e", "p", ["https://x/manifest.json"]) is True
    assert calls == ["login", "addonCollectionGet", "logout"], "no addonCollectionSet when nothing changes"


def test_a_failed_login_is_reported_without_the_password(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    def refuse(url: str, payload: Any = None, *a: Any, **k: Any) -> Any:
        return {"error": {"code": 3, "message": "Wrong passphrase"}}

    monkeypatch.setattr(sb, "request", refuse)
    monkeypatch.setattr(sb, "configure_server", lambda *_: True)
    cfg = tmp_path / "bootstrap.json"
    cfg.write_text(json.dumps({"server": {"url": "http://s", "settings": {}}, "addons": []}))
    monkeypatch.setattr(sb.os, "environ", {"BOOTSTRAP_CONFIG": str(cfg), "STREMIO_EMAIL": "me@example.org", "STREMIO_PASSWORD": "hunter2"})
    assert sb.main() == 1
    out = capsys.readouterr().out
    monkeypatch.setitem(sb.os.environ, "BOOTSTRAP_SOFT", "1")
    assert sb.main() == 0, "the sync hook reports but does not fail"
    out = capsys.readouterr().out + out
    assert "Wrong passphrase" in out and "hunter2" not in out and "me@example.org" not in out
