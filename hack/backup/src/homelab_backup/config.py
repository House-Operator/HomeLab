"""Fixed, non-secret settings of the HomeLab Vault and cluster."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from homelab_bootstrap.errors import ConfigurationError

VAULT_ADDR = "http://vault.lan"
JWT_MOUNT = "github-actions"
AUDIENCE = "https://github.com/House-Operator"
KV_MOUNT = "house-operator"
# Zigbee2MQTT frontend websocket (same LAN gateway route the UI uses; base_url is "/").
ZIGBEE2MQTT_WS = "ws://zigbee2mqtt.lan/api"
TFVARS = Path("tofu/clusters/prod/talos_cluster.auto.tfvars")

REPO_CLUSTER = "restic-cluster"
REPO_APPS = "restic-apps"

ROLE_APPS = "house-operator-backup-apps"
ROLE_CLUSTER = "house-operator-backup"
K8S_ROLE_APPS = "backup-apps"
K8S_ROLE_CLUSTER = "backup-cluster"

_ENDPOINT = re.compile(r'^\s*endpoint\s*=\s*"(https://[^"]+)"', re.MULTILINE)
_VIP = re.compile(r'^\s*vip\s*=\s*"([^"]+)"', re.MULTILINE)


@dataclass(frozen=True)
class Cluster:
    endpoint: str  # https://<vip>:6443
    vip: str


def read_cluster(repo: Path) -> Cluster:
    """The API endpoint and VIP, from the same tfvars file that builds the cluster."""
    try:
        text = (repo / TFVARS).read_text()
    except OSError as error:
        raise ConfigurationError(f"cannot read {TFVARS}: {error.strerror}") from None
    endpoint, vip = _ENDPOINT.search(text), _VIP.search(text)
    if endpoint is None or vip is None:
        raise ConfigurationError(f"{TFVARS} has no cluster endpoint/vip")
    return Cluster(endpoint=endpoint.group(1), vip=vip.group(1))
