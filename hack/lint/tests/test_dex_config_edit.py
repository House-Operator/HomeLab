"""End-to-end test of scripts/dex-config-edit.sh against fake kubectl/kubeseal (no cluster, no secrets)."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "dex-config-edit.sh"

CONFIG = """\
issuer: https://dex.example/dex
connectors:
  - type: github
    id: github
    config:
      clientID: gh-id
      clientSecret: gh-secret
      orgs:
        - name: House-Operator
          teams: [admins]
staticClients:
  - id: grafana
    name: Grafana
    secret: grafana-secret
    redirectURIs: [https://grafana.example/login]
"""


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    (tmp_path / "k8s/apps/auth/dex/manifests").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    secret = {"data": {"config.yaml": base64.b64encode(CONFIG.encode()).decode()}}
    (tmp_path / "secret.json").write_text(json.dumps(secret))
    (bin_dir / "kubectl").write_text(f"#!/bin/sh\ncat {tmp_path}/secret.json\n")
    (bin_dir / "kubeseal").write_text(
        '#!/bin/sh\nn=$(ls "$OUTDIR" | wc -l)\ncat > "$OUTDIR/in$n.json"\n'
        'printf "kind: SealedSecret\\nspec: {encryptedData: {x: ENC}}\\n"\n'
    )
    for tool in bin_dir.iterdir():
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "kc").write_text("")
    return tmp_path


def run(sandbox: Path, *args: str) -> subprocess.CompletedProcess[str]:
    outdir = sandbox / f"out{len(list(sandbox.glob('out*')))}"
    outdir.mkdir()
    env = {
        **os.environ,
        "PATH": f"{sandbox / 'bin'}:{os.environ['PATH']}",
        "KUBECONFIG_HOMELAB": str(sandbox / "kc"),
        "OUTDIR": str(outdir),
    }
    result = subprocess.run(  # noqa: S603
        ["bash", str(sandbox / "scripts" / SCRIPT.name), *args],  # noqa: S607
        capture_output=True, text=True, env=env, check=False,
    )
    result.outdir = outdir  # type: ignore[attr-defined]
    return result


def sent_to_kubeseal(result: subprocess.CompletedProcess[str]) -> list[dict]:
    return [json.loads(f.read_text()) for f in sorted(result.outdir.glob("*.json"))]  # type: ignore[attr-defined]


def embedded_python(script: str) -> str:
    """The Python exactly as bash hands it to `python3 -c`, i.e. after shell quote processing."""
    block = re.search(r"^PY='.*?^'$", script, re.S | re.M)
    assert block
    return subprocess.run(  # noqa: S603
        ["bash", "-c", f'{block.group(0)}\nprintf "%s" "$PY"'],  # noqa: S607
        capture_output=True, text=True, check=True,
    ).stdout


def test_embedded_python_is_valid() -> None:
    """The Python lives inside a single-quoted shell string: a stray quote silently breaks it."""
    compile(embedded_python(SCRIPT.read_text()), "PY", "exec")


def test_show_prints_structure_without_secrets(sandbox: Path) -> None:
    result = run(sandbox, "show")
    assert result.returncode == 0, result.stderr
    assert "grafana" in result.stdout and "admins" in result.stdout
    assert "gh-secret" not in result.stdout and "grafana-secret" not in result.stdout


def test_ensure_team_adds_the_team_and_reseals(sandbox: Path) -> None:
    result = run(sandbox, "ensure-team", "viewonly")
    assert result.returncode == 0, result.stderr
    assert "sealed dex/dex-config" in result.stdout
    (secret,) = sent_to_kubeseal(result)
    cfg = yaml.safe_load(secret["stringData"]["config.yaml"])
    assert cfg["connectors"][0]["config"]["orgs"][0]["teams"] == ["admins", "viewonly"]
    assert secret["metadata"] == {"name": "dex-config", "namespace": "dex"}
    assert (sandbox / "k8s/apps/auth/dex/manifests/dex-config.sealedsecret.yaml").is_file()


def test_ensure_team_is_a_noop_when_already_listed(sandbox: Path) -> None:
    result = run(sandbox, "ensure-team", "admins")
    assert result.returncode == 0 and "already listed" in result.stdout
    assert sent_to_kubeseal(result) == []


def test_add_client_shares_one_secret_between_dex_and_the_consumer(sandbox: Path) -> None:
    out = sandbox / "consumer.sealedsecret.yaml"
    result = run(
        sandbox, "add-client", "hass-sso", "https://hass.lan/oauth2/callback",
        "oauth2-proxy", "oauth2-proxy-secrets", "--out", str(out), "--name", "Hass SSO",
    )
    assert result.returncode == 0, result.stderr
    secrets = {s["metadata"]["name"]: s for s in sent_to_kubeseal(result)}
    cfg = yaml.safe_load(secrets["dex-config"]["stringData"]["config.yaml"])
    client = next(c for c in cfg["staticClients"] if c["id"] == "hass-sso")
    assert client["redirectURIs"] == ["https://hass.lan/oauth2/callback"]
    assert {c["id"] for c in cfg["staticClients"]} == {"grafana", "hass-sso"}
    consumer = secrets["oauth2-proxy-secrets"]
    assert consumer["metadata"]["namespace"] == "oauth2-proxy"
    assert consumer["stringData"]["client-secret"] == client["secret"]
    assert len(base64.urlsafe_b64decode(consumer["stringData"]["cookie-secret"])) == 32
    assert out.is_file()
