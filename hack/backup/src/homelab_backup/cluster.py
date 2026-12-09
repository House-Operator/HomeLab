"""backup-cluster: sealed-secrets key, Vault raft snapshot, Talos etcd snapshot -> restic.

No Kubernetes credential is involved: the sealed-secrets private keys are read from Vault KV
(copied there by the secrets-to-vault job), the Vault snapshot comes over Vault's HTTP API and
the etcd snapshot over the Talos API with a client cert that has only the os:etcd:backup role.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import UTC, datetime

from homelab_backup import config, restic
from homelab_backup.session import Session
from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.proc import Runner
from homelab_bootstrap.state import write_atomic

CERT_MARK = "-----BEGIN CERTIFICATE-----"
KEY_MARK = "PRIVATE KEY-----"
# The controller adds a key every 30 days; the copy in KV is refreshed by hand, so say so loudly.
STALE_AFTER_DAYS = 35


def _pem(value: str, marker: str, what: str, name: str) -> str:
    """PEM text, whether KV holds it as is or base64-encoded (never echoes the value)."""
    if marker in value:
        return value
    try:
        decoded = base64.b64decode(value, validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        decoded = ""
    if marker not in decoded:
        raise BootstrapError(f"{config.SEALED_KEYS_DIR}/{name}: {what} is not PEM")
    return decoded


def _key_age_days(runner: Runner, certificate: str) -> int | None:
    """Days since the key's certificate became valid (the key's creation), or None if unknown."""
    result = runner.run(
        "openssl", "x509", "-noout", "-startdate", input_text=certificate, check=False
    )
    _, _, stamp = result.stdout.strip().partition("=")
    try:
        started = datetime.strptime(stamp, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    except ValueError:
        return None
    return (datetime.now(UTC) - started).days


def warn_if_stale(runner: Runner, certificates: list[str]) -> None:
    ages = [age for age in (_key_age_days(runner, crt) for crt in certificates) if age is not None]
    if not ages:
        log.warning("::warning::could not determine the age of the sealed-secrets keys in Vault KV")
    elif min(ages) > STALE_AFTER_DAYS:
        log.warning(
            "::warning::the newest sealed-secrets key in Vault KV is %d days old; the controller "
            "rotates every 30 days, so a newer key probably only exists in the cluster. Copy it "
            "to KV (see hack/backup/README.md), otherwise a restore cannot decrypt newer secrets.",
            min(ages),
        )


def sealed_secrets_export(session: Session) -> str:
    """Every sealed-secrets key as a Secret List, in the format the restore side applies."""
    vault = session.vault
    names = sorted(
        name
        for name in vault.list_kv(config.KV_MOUNT, config.SEALED_KEYS_DIR)
        if name.startswith(config.SEALED_KEY_PREFIX) and not name.endswith("/")
    )
    if not names:
        raise BootstrapError(f"no {config.SEALED_KEY_PREFIX}* in KV {config.SEALED_KEYS_DIR}")
    items: list[dict[str, object]] = []
    certificates: list[str] = []
    for name in names:
        fields = vault.read_kv(config.KV_MOUNT, f"{config.SEALED_KEYS_DIR}/{name}")
        if "tls.crt" not in fields or "tls.key" not in fields:
            raise BootstrapError(f"{config.SEALED_KEYS_DIR}/{name} lacks tls.crt or tls.key")
        crt = _pem(fields["tls.crt"], CERT_MARK, "tls.crt", name)
        key = _pem(fields["tls.key"], KEY_MARK, "tls.key", name)
        certificates.append(crt)
        items.append(
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "type": "kubernetes.io/tls",
                "metadata": {
                    "name": name,
                    "namespace": "kube-system",
                    "labels": {config.SEALED_KEY_LABEL: "active"},
                },
                "data": {
                    "tls.crt": base64.b64encode(crt.encode()).decode(),
                    "tls.key": base64.b64encode(key.encode()).decode(),
                },
            }
        )
    log.info("exported %d sealed-secrets key(s) from Vault KV", len(items))
    warn_if_stale(session.runner, certificates)
    document = {"apiVersion": "v1", "kind": "List", "items": items}
    return json.dumps(document, indent=2) + "\n"  # JSON is YAML; kubectl apply reads either


def backup_cluster(session: Session) -> None:
    runner = session.runner
    env = restic.environment(session, config.REPO_CLUSTER)
    talosconfig = session.vault.read_kv(config.KV_MOUNT, "talos-backup")["talosconfig"]
    work = session.workdir / "dr"
    work.mkdir(mode=0o700)

    write_atomic(work / "sealed-secrets-key.yaml", sealed_secrets_export(session))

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
