"""R2 access: restic gets its credentials through its env, the state goes through boto3."""

from __future__ import annotations

import getpass
import os
import socket
from pathlib import Path

from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.inputs import Inputs
from homelab_bootstrap.proc import Runner
from homelab_bootstrap.state_store import STATE_KEY, S3Bucket, StateStore, make_client

REPO_CLUSTER = "restic-cluster"
REPO_APPS = "restic-apps"
STATE_OBJECT = STATE_KEY
# Wait this long for a restic lock held by someone else (e.g. a running backup) before failing.
LOCK_WAIT = "2m"


def restic_env(inputs: Inputs, repo: str) -> dict[str, str]:
    r2 = inputs.r2
    return {
        "RESTIC_REPOSITORY": f"s3:{r2.s3_api}/{r2.bucket}/{repo}",
        "RESTIC_PASSWORD": inputs.restic.password.get_secret_value(),
        "AWS_ACCESS_KEY_ID": r2.access_key_id.get_secret_value(),
        "AWS_SECRET_ACCESS_KEY": r2.secret_access_key.get_secret_value(),
        "AWS_DEFAULT_REGION": "auto",
    }


def repo_opens(runner: Runner, inputs: Inputs, repo: str) -> bool:
    """True if the restic repository can be opened with the given password (a creds check)."""
    result = runner.run("restic", "cat", "config", env=restic_env(inputs, repo), check=False)
    return result.ok


def check_repo(runner: Runner, inputs: Inputs, repo: str) -> str:
    """`ok` | `absent` (no repository there yet) | `wrong-password` | `error`."""
    result = runner.run("restic", "cat", "config", env=restic_env(inputs, repo), check=False)
    if result.ok:
        return "ok"
    text = result.stderr.lower()
    if "wrong password" in text or "no key found" in text:
        return "wrong-password"
    if "does not exist" in text or "is there a repository" in text or "nosuchkey" in text:
        return "absent"
    return "error"


def clear_stale_locks(runner: Runner, inputs: Inputs, repo: str) -> None:
    """Remove restic locks left behind by an interrupted run (e.g. a killed `forget --prune`).

    `restic unlock` without `--remove-all` only deletes locks that are no longer refreshed
    (30+ minutes), never a live one, so a running backup is left alone. In plan mode nothing is
    changed: the locks are only reported.
    """
    env = restic_env(inputs, repo)
    found = runner.run("restic", "list", "locks", env=env, check=False)
    count = len([line for line in found.stdout.splitlines() if line.strip()]) if found.ok else 0
    if not count:
        return
    if runner.plan_only:
        log.warning(
            "restic %s holds %d lock(s); a real run removes the stale ones (restic unlock)",
            repo, count,
        )  # fmt: skip
        return
    runner.run("restic", "unlock", env=env, check=False, mutating=True)
    left = runner.run("restic", "list", "locks", env=env, check=False)
    remaining = len([line for line in left.stdout.splitlines() if line.strip()]) if left.ok else 0
    if remaining:
        log.warning(
            "restic %s still has %d live lock(s) (another run is using it); commands will wait "
            "up to %s", repo, remaining, LOCK_WAIT,
        )  # fmt: skip
    else:
        log.info("restic %s: removed %d stale lock(s)", repo, count)


def has_snapshot(runner: Runner, inputs: Inputs, repo: str, tag: str) -> bool:
    result = runner.run(
        "restic", "snapshots", "--retry-lock", LOCK_WAIT, "--tag", tag, "--json", "--latest", "1",
        env=restic_env(inputs, repo), check=False,
    )  # fmt: skip
    return result.ok and result.stdout.strip() not in {"", "null", "[]"}


def restore_latest(
    runner: Runner, inputs: Inputs, repo: str, tag: str, *, target: Path, include: str
) -> Path:
    """Restore the newest snapshot with `tag` into `target` and return the file `include`."""
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    runner.run(
        "restic", "restore", "--retry-lock", LOCK_WAIT, "latest", "--tag", tag,
        "--target", str(target),
        "--include", f"**/{include}", env=restic_env(inputs, repo),
    )  # fmt: skip
    found = next(iter(sorted(target.rglob(include))), None)
    if found is None:
        raise BootstrapError(f"restic snapshot (tag {tag}) did not contain {include}")
    return found


def state_owner() -> str:
    """Names this process as the holder of the state lock (one name for lock, push and unlock)."""
    return f"homelab-bootstrap-{getpass.getuser()}@{socket.gethostname()}-{os.getpid()}"


def state_store(inputs: Inputs, owner: str) -> StateStore:
    """The R2 state with locking; CI uses the same class (`homelab-bootstrap state …`)."""
    r2 = inputs.r2
    client = make_client(
        r2.s3_api, r2.access_key_id.get_secret_value(), r2.secret_access_key.get_secret_value()
    )
    return StateStore(S3Bucket(client, r2.bucket), owner)
