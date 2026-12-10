"""One job's worth of credentials: logged in on entry, revoked and shredded on exit.

Everything the job writes (talosconfig, snapshots, the key export) lives in a private 0700
directory below RUNNER_TEMP. On success, on any error and on SIGTERM/SIGINT the files are
shredded and the Vault token is revoked.
"""

from __future__ import annotations

import contextlib
import signal
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

from homelab_backup import config
from homelab_backup.config import Cluster
from homelab_backup.vault import Transport, VaultClient, github_oidc_token
from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.github import default_transport
from homelab_bootstrap.proc import Runner
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.state import shred_dir
from homelab_bootstrap.state_store import (
    S3Bucket,
    StateStore,
    make_client,
    state_owner_from_env,
)


@dataclass(frozen=True)
class Session:
    runner: Runner
    vault: VaultClient
    workdir: Path
    cluster: Cluster


def make_lock(r2: Mapping[str, str], owner: str) -> StateStore:
    """The HomeLab R2 lock (shared with every other infrastructure job and the bootstrap tool)."""
    client = make_client(r2["s3_api"], r2["access_key_id"], r2["secret_access_key"])
    return StateStore(S3Bucket(client, r2["bucket"]), owner)


def _terminate(signum: int, _frame: FrameType | None) -> None:
    raise SystemExit(128 + signum)  # unwinds through the finally blocks below


@contextmanager
def open_session(
    *,
    role: str,
    env: Mapping[str, str],
    runner: Runner,
    repo: Path,
    transport: Transport = default_transport,
    vault_addr: str = config.VAULT_ADDR,
) -> Generator[Session]:
    cluster = config.read_cluster(repo)
    base = env.get("RUNNER_TEMP")
    workdir = Path(tempfile.mkdtemp(prefix="homelab-backup-", dir=base))  # mkdtemp is 0700
    previous = {sig: signal.signal(sig, _terminate) for sig in (signal.SIGTERM, signal.SIGINT)}
    vault = VaultClient(addr=vault_addr, transport=transport)
    lock: StateStore | None = None
    try:
        jwt = github_oidc_token(env, config.AUDIENCE, transport)
        vault.login_jwt(config.JWT_MOUNT, role, jwt)
        log.info("logged in to Vault as %s", role)
        # Never overlap an apply, an upgrade, the bootstrap tool or the other backup: wait for
        # the lock (up to 5 minutes), hold it while the job runs, release it first on exit.
        r2 = vault.read_kv(config.KV_MOUNT, "r2")
        REDACTOR.register(r2["access_key_id"], r2["secret_access_key"])
        lock = make_lock(r2, state_owner_from_env(env))
        lock.lock()
        yield Session(runner=runner, vault=vault, workdir=workdir, cluster=cluster)
    finally:
        try:
            if lock is not None:
                try:
                    lock.unlock()
                except BootstrapError as error:
                    log.warning(
                        "could not release the HomeLab lock (%s); it expires on its own", error
                    )
            if vault.token:
                try:
                    vault.revoke_self()
                    log.info("revoked the Vault token (and with it every minted credential)")
                except BootstrapError as error:
                    log.warning(
                        "could not revoke the Vault token (%s); it expires on its own", error
                    )
        finally:
            shred_dir(workdir)
            for sig, handler in previous.items():
                with contextlib.suppress(ValueError):
                    signal.signal(sig, handler)
