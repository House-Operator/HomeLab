"""backup-cluster: sealed-secrets key, Vault raft snapshot, Talos etcd snapshot -> restic."""

from __future__ import annotations

import json
from typing import cast

from homelab_backup import config, kubeconfig, restic
from homelab_backup.session import Session
from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.state import write_atomic

KEY_LABEL = "sealedsecrets.bitnami.com/sealed-secrets-key"
VOLATILE = (
    "resourceVersion", "uid", "creationTimestamp", "managedFields", "ownerReferences", "generation",
)  # fmt: skip


def sanitise_keys(raw: str) -> str:
    """Strip server-managed fields so the keys re-apply cleanly on a fresh cluster."""
    document = cast(dict[str, object], json.loads(raw))
    items = cast(list[dict[str, object]], document.get("items") or [])
    if not items:
        raise BootstrapError("no sealed-secrets key found in kube-system")
    for item in items:
        metadata = cast(dict[str, object], item.get("metadata") or {})
        for name in VOLATILE:
            metadata.pop(name, None)
        REDACTOR.register(
            *(str(v) for v in cast(dict[str, object], item.get("data") or {}).values())
        )
    return json.dumps(document, indent=2) + "\n"  # JSON is YAML; kubectl apply reads either


def backup_cluster(session: Session) -> None:
    runner = session.runner
    env = restic.environment(session, config.REPO_CLUSTER)
    talosconfig = session.vault.read_kv(config.KV_MOUNT, "talos-backup")["talosconfig"]
    kube = kubeconfig.mint(session, config.K8S_ROLE_CLUSTER, "kube-system")
    work = session.workdir / "dr"
    work.mkdir(mode=0o700)

    log.info("exporting the sealed-secrets key")
    listing = runner.run(
        "kubectl", "get", "secret", "-n", "kube-system", "-l", KEY_LABEL, "-o", "json", env=kube
    ).stdout
    keys = work / "sealed-secrets-key.yaml"
    write_atomic(keys, sanitise_keys(listing))

    log.info("taking the Vault raft snapshot")
    size = session.vault.raft_snapshot(work / "vault-raft.snap")
    log.info("vault-raft.snap: %d bytes", size)

    log.info("taking the Talos etcd snapshot")
    talos = session.workdir / "talosconfig"
    write_atomic(talos, talosconfig)
    vip = session.cluster.vip
    runner.run(
        "talosctl", "--talosconfig", str(talos), "-e", vip, "-n", vip,
        "etcd", "snapshot", str(work / "talos-etcd.snap"),
    )  # fmt: skip

    restic.ensure_repo(runner, env)
    for name, tag in (
        ("sealed-secrets-key.yaml", "sealed-secrets-key"),
        ("vault-raft.snap", "vault-raft"),
        ("talos-etcd.snap", "talos-etcd"),
    ):
        restic.backup_file(runner, env, work / name, ["dr", tag])
    restic.prune(runner, env, "dr")
