"""A kubeconfig for one minted ServiceAccount token (0600, inside the session workdir)."""

from __future__ import annotations

import base64
import json

from homelab_backup import config
from homelab_backup.session import Session
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.state import write_atomic

CONTEXT = "backup"


def render(server: str, ca_pem: str, token: str, namespace: str) -> str:
    """JSON is valid YAML, so kubectl reads it as is."""
    return json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Config",
            "clusters": [
                {
                    "name": CONTEXT,
                    "cluster": {
                        "server": server,
                        "certificate-authority-data": base64.b64encode(ca_pem.encode()).decode(),
                    },
                }
            ],
            "users": [{"name": CONTEXT, "user": {"token": token}}],
            "contexts": [
                {
                    "name": CONTEXT,
                    "context": {"cluster": CONTEXT, "user": CONTEXT, "namespace": namespace},
                }
            ],
            "current-context": CONTEXT,
        },
        indent=2,
    )


def mint(session: Session, k8s_role: str, namespace: str) -> dict[str, str]:
    """Mint a job-scoped credential and return the env that makes kubectl use it."""
    ca_pem = session.vault.read_kv(config.KV_MOUNT, "k8s-api")["ca_pem"]
    lease = session.vault.kubernetes_credentials(k8s_role, namespace)
    REDACTOR.register(lease.token)
    path = session.workdir / "kubeconfig"
    write_atomic(path, render(session.cluster.endpoint, ca_pem, lease.token, namespace))
    return {"KUBECONFIG": str(path)}
