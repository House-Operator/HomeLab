"""Vault: initialise or restore from the R2 raft snapshot, unseal, and keep KV in step.

Secrets (unseal keys, tokens, KV values) move only through `kubectl exec -i` stdin — never
argv, never disk, never logs. Restoring a snapshot into a freshly initialised Vault replaces its
data *and* its barrier keys, so afterwards the OLD unseal keys (the `vault-init` Secret, decrypted
by the restored sealed-secrets key) apply; the in-cluster `vault-unseal` Deployment uses them.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from typing import cast

from homelab_bootstrap import r2
from homelab_bootstrap.cluster import kubectl, live_secret
from homelab_bootstrap.console import log
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import BootstrapError, GuidedStepError
from homelab_bootstrap.proc import Result
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.state import write_atomic

NAMESPACE = "vault"
POD = "vault-0"
MOUNT = "house-operator"
SNAPSHOT_PATH = "/vault/data/_dr-restore.snap"
POD_WAIT_SECONDS = 900
UNSEAL_WAIT_SECONDS = 120
SHARES, THRESHOLD = 5, 3
PREAMBLE = "export VAULT_ADDR=http://127.0.0.1:8200; "


@dataclass(frozen=True)
class Credentials:
    unseal_keys: tuple[str, ...]
    root_token: str


def _exec(
    ctx: Context,
    script: str,
    *,
    stdin: str | None = None,
    stdin_bytes: bytes | None = None,
    mutating: bool = False,
    check: bool = True,
) -> Result:
    return kubectl(
        ctx, "-n", NAMESPACE, "exec", "-i", POD, "--", "sh", "-c", PREAMBLE + script,
        input_text=stdin, input_bytes=stdin_bytes, mutating=mutating, check=check,
    )  # fmt: skip


def _with_token(
    ctx: Context, token: str, script: str, *, extra: str = "", mutating: bool = False
) -> Result:
    """Run a vault command with the token read from the first stdin line (not argv/env)."""
    return _exec(
        ctx,
        f"read -r VAULT_TOKEN; export VAULT_TOKEN; {script}",
        stdin=f"{token}\n{extra}",
        mutating=mutating,
    )


def status(ctx: Context) -> dict[str, object] | None:
    out = _exec(ctx, "vault status -format=json", check=False)
    if out.returncode not in (0, 2) or not out.stdout.strip():
        return None
    return cast(dict[str, object], json.loads(out.stdout))


def wait_for_pod(ctx: Context) -> None:
    deadline = time.monotonic() + POD_WAIT_SECONDS
    while True:
        phase = kubectl(
            ctx, "-n", NAMESPACE, "get", "pod", POD, "-o", "jsonpath={.status.phase}", check=False
        )
        if phase.ok and phase.stdout.strip() == "Running" and status(ctx) is not None:
            return
        if time.monotonic() > deadline:
            raise BootstrapError("vault-0 did not start (is Argo CD syncing the vault app?)")
        time.sleep(10)


def old_credentials(ctx: Context) -> Credentials | None:
    """Unseal keys + root token from the (restored, decrypted) `vault-init` Secret."""
    secret = live_secret(ctx, NAMESPACE, "vault-init")
    if secret is None:
        return None
    keys = tuple(v for k, v in sorted(secret.items()) if k.startswith("unseal-key-"))
    token = secret.get("root-token", "")
    REDACTOR.register(*keys, token)
    return Credentials(keys, token) if keys and token else None


def unseal(ctx: Context, keys: tuple[str, ...]) -> None:
    for key in keys[:THRESHOLD]:
        _exec(
            ctx, 'read -r k; vault operator unseal "$k" >/dev/null', stdin=key + "\n", mutating=True
        )


def _initialise(ctx: Context) -> Credentials:
    out = _exec(
        ctx,
        f"vault operator init -key-shares={SHARES} -key-threshold={THRESHOLD} -format=json",
        mutating=True,
    )
    if ctx.plan_only:
        return Credentials((), "")
    data = cast(dict[str, object], json.loads(out.stdout))
    keys = tuple(cast(list[str], data["unseal_keys_b64"]))
    token = str(data["root_token"])
    REDACTOR.register(*keys, token)
    return Credentials(keys, token)


def _restore_snapshot(ctx: Context, creds: Credentials) -> None:
    target = ctx.workdir / "restore-vault"
    snapshot = r2.restore_latest(
        ctx.runner, ctx.inputs, r2.REPO_CLUSTER, "vault-raft",
        target=target, include="vault-raft.snap",
    )  # fmt: skip
    try:
        if not ctx.guide.confirm(
            "Restore the Vault raft snapshot from R2 into the new, empty Vault "
            "(replaces its data and unseal keys with the snapshot's)?"
        ):
            raise GuidedStepError("Vault restore not confirmed")
        _exec(ctx, f"cat > {SNAPSHOT_PATH}", stdin_bytes=snapshot.read_bytes(), mutating=True)
        _with_token(
            ctx, creds.root_token,
            f"vault operator raft snapshot restore -force {SNAPSHOT_PATH}", mutating=True,
        )  # fmt: skip
        _exec(ctx, f"rm -f {SNAPSHOT_PATH}", mutating=True, check=False)
    finally:
        shutil.rmtree(target, ignore_errors=True)


def _wait_unsealed(ctx: Context, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        current = status(ctx)
        if current is not None and current.get("sealed") is False:
            return True
        time.sleep(5)
    return False


def _unseal_with_old_keys(ctx: Context) -> Credentials:
    if _wait_unsealed(ctx, UNSEAL_WAIT_SECONDS):
        creds = old_credentials(ctx)
        if creds is not None:
            return creds
    creds = old_credentials(ctx)
    if creds is None:
        raise GuidedStepError(
            "Vault is sealed and the 'vault-init' Secret is not available (the sealed-secrets "
            "key must be restored first). Unseal Vault manually, then re-run."
        )
    unseal(ctx, creds.unseal_keys)
    if not _wait_unsealed(ctx, 60):
        raise GuidedStepError(
            "Vault is still sealed with the keys from 'vault-init'. If an earlier run initialised "
            "this Vault but died before the restore, its new keys are lost: delete the vault "
            "StatefulSet's PVCs (kubectl -n vault delete pvc -l app.kubernetes.io/name=vault), let "
            "Argo CD recreate the pods and re-run."
        )
    return creds


def ensure_vault(ctx: Context) -> Credentials | None:
    """Bring Vault to initialised + unsealed, restoring from R2 when it is brand new."""
    if ctx.plan_only and status(ctx) is None:
        log.info("[plan] Vault is not reachable yet; would wait, init/restore and unseal")
        return None
    wait_for_pod(ctx)
    current = status(ctx) or {}
    if current.get("initialized") is True:
        if current.get("sealed") is True:
            return _unseal_with_old_keys(ctx)
        log.info("ok: Vault initialised and unsealed")
        return old_credentials(ctx)

    snapshot = r2.has_snapshot(ctx.runner, ctx.inputs, r2.REPO_CLUSTER, "vault-raft")
    creds = _initialise(ctx)
    if ctx.plan_only:
        return None
    unseal(ctx, creds.unseal_keys)
    if snapshot:
        _restore_snapshot(ctx, creds)
        return _unseal_with_old_keys(ctx)
    return _fresh_vault(ctx, creds)


def _fresh_vault(ctx: Context, creds: Credentials) -> Credentials:
    """No snapshot in R2: persist the new keys, recreate the KV mount and the fallback KV."""
    log.warning(
        "No vault-raft snapshot in R2: initialised a NEW Vault; KV comes from the input file."
    )
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "vault-init", "namespace": NAMESPACE},
        "type": "Opaque",
        "stringData": {
            **{f"unseal-key-{i}": k for i, k in enumerate(creds.unseal_keys, start=1)},
            "root-token": creds.root_token,
        },
    }
    kubectl(ctx, "apply", "-f", "-", input_text=json.dumps(secret), mutating=True)
    path = ctx.workdir / "vault-init.secret.json"
    write_atomic(path, json.dumps(secret), 0o600)
    sealed = ctx.repo / "k8s/apps/security/vault/manifests/vault-init.sealedsecret.yaml"
    ctx.guide.step(
        "commit the new vault-init SealedSecret",
        "Vault's new unseal keys exist only in the cluster. Seal them into the repository, "
        "commit and push (a PR), then delete the plaintext file.",
        [
            f"kubeseal --format yaml < {path} > {sealed}",
            f"rm -P {path}   # or: shred -u {path}",
        ],
        lambda: not path.exists(),
    )
    ensure_mount(ctx, creds.root_token)
    write_kv_fallback(ctx, creds.root_token)
    return creds


def ensure_mount(ctx: Context, token: str) -> None:
    out = _with_token(ctx, token, "vault secrets list -format=json")
    if f"{MOUNT}/" in cast(dict[str, object], json.loads(out.stdout or "{}")):
        return
    _with_token(ctx, token, f"vault secrets enable -path={MOUNT} -version=2 kv", mutating=True)


def kv_field(ctx: Context, token: str, path: str, field: str) -> str | None:
    result = _exec(
        ctx,
        f"read -r VAULT_TOKEN; export VAULT_TOKEN; "
        f"vault kv get -mount={MOUNT} -field={field} {path}",
        stdin=token + "\n",
        check=False,
    )
    return result.stdout.strip() if result.ok else None


def kv_patch(ctx: Context, token: str, path: str, values: dict[str, str]) -> None:
    _with_token(
        ctx, token, f"vault kv patch -mount={MOUNT} {path} - >/dev/null 2>&1 "
        f"|| vault kv put -mount={MOUNT} {path} - >/dev/null",
        extra=json.dumps(values), mutating=True,
    )  # fmt: skip


def write_kv_fallback(ctx: Context, token: str) -> None:
    for path, fields in ctx.inputs.vault.kv_fallback.items():
        wanted = {k: v.get_secret_value() for k, v in fields.items()}
        if all(kv_field(ctx, token, path, k) == v for k, v in wanted.items()):
            continue
        kv_patch(ctx, token, path, wanted)


def sync_generated_secrets(ctx: Context, creds: Credentials | None) -> None:
    """KV values this run created (the Proxmox token) must replace the stale ones in Vault."""
    if creds is None or not ctx.created_api_token or ctx.api_token is None:
        return
    value = ctx.api_token.get_secret_value()
    if kv_field(ctx, creds.root_token, "proxmox/hp", "provider_api_token") == value:
        return
    log.info("updating proxmox/hp provider_api_token in Vault (the token was recreated)")
    kv_patch(ctx, creds.root_token, "proxmox/hp", {"provider_api_token": value})
