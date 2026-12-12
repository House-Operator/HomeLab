"""Fixed, non-secret settings of the HomeLab Vault and cluster."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from homelab_bootstrap.errors import ConfigurationError

VAULT_ADDR = "https://vault.lan"
JWT_MOUNT = "github-actions"
AUDIENCE = "https://github.com/House-Operator"
KV_MOUNT = "house-operator"
# Zigbee2MQTT frontend websocket (same LAN gateway route the UI uses; base_url is "/").
ZIGBEE2MQTT_WS = "wss://zigbee2mqtt.lan/api"
TFVARS = Path("tofu/clusters/prod/talos_cluster.auto.tfvars")

REPO_CLUSTER = "restic-cluster"
REPO_APPS = "restic-apps"

ROLE_APPS = "house-operator-backup-apps"
ROLE_CLUSTER = "house-operator-backup-cluster"

# The sealed-secrets controller's private keys, copied into KV by the secrets-to-vault job.
SEALED_KEYS_DIR = "k8s-secrets/kube-system"
SEALED_KEY_PREFIX = "sealed-secrets-key"
SEALED_KEY_LABEL = "sealedsecrets.bitnami.com/sealed-secrets-key"

_VIP = re.compile(r'^\s*vip\s*=\s*"([^"]+)"', re.MULTILINE)


@dataclass(frozen=True)
class Cluster:
    vip: str  # the control-plane VIP: Talos API endpoint for the etcd snapshot


def read_cluster(repo: Path) -> Cluster:
    """The control-plane VIP, from the same tfvars file that builds the cluster."""
    try:
        text = (repo / TFVARS).read_text()
    except OSError as error:
        raise ConfigurationError(f"cannot read {TFVARS}: {error.strerror}") from None
    vip = _VIP.search(text)
    if vip is None:
        raise ConfigurationError(f"{TFVARS} has no cluster vip")
    return Cluster(vip=vip.group(1))
