"""restic against R2 with credentials only in the per-call environment (never argv)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from homelab_backup import config
from homelab_backup.session import Session
from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.proc import Runner


def environment(session: Session, repo: str) -> dict[str, str]:
    r2 = session.vault.read_kv(config.KV_MOUNT, "r2")
    password = session.vault.read_kv(config.KV_MOUNT, "restic")["password"]
    return {
        "RESTIC_REPOSITORY": f"s3:{r2['s3_api']}/{r2['bucket']}/{repo}",
        "RESTIC_PASSWORD": password,
        "AWS_ACCESS_KEY_ID": r2["access_key_id"],
        "AWS_SECRET_ACCESS_KEY": r2["secret_access_key"],
        "AWS_DEFAULT_REGION": "auto",
    }


def ensure_repo(runner: Runner, env: dict[str, str]) -> None:
    if not runner.run("restic", "cat", "config", env=env, check=False).ok:
        log.info("initialising the restic repository")
        runner.run("restic", "init", env=env, mutating=True)


# Wait this long for a lock held by someone else (e.g. an operator's restic session) instead of
# failing at once. restic >= 0.16.
LOCK_WAIT = "5m"


def _tag_args(tags: Sequence[str]) -> list[str]:
    return [arg for tag in tags for arg in ("--tag", tag)]


def backup_bytes(
    runner: Runner, env: dict[str, str], data: bytes, filename: str, tags: Sequence[str]
) -> None:
    """restic backup --stdin: nothing touches the disk."""
    runner.run(
        "restic", "backup", "--retry-lock", LOCK_WAIT, "--stdin", "--stdin-filename", filename,
        *_tag_args(tags), input_bytes=data, env=env, mutating=True,
    )  # fmt: skip


def backup_file(runner: Runner, env: dict[str, str], path: Path, tags: Sequence[str]) -> None:
    runner.run(
        "restic", "backup", "--retry-lock", LOCK_WAIT, *_tag_args(tags), str(path),
        env=env, mutating=True,
    )  # fmt: skip


def prune(runner: Runner, env: dict[str, str], tag: str) -> None:
    # `unlock` without --remove-all only removes STALE locks (not refreshed for 30+ minutes,
    # e.g. left behind by an interrupted restic run); a live lock is kept and waited for below.
    runner.run("restic", "unlock", env=env, mutating=True)
    runner.run(
        "restic", "forget", "--retry-lock", LOCK_WAIT, "--tag", tag,
        "--keep-daily", "7", "--keep-weekly", "4", "--prune",
        env=env, mutating=True,
    )  # fmt: skip
    listing = runner.run("restic", "snapshots", "--tag", tag, env=env)
    if not listing.ok:
        raise BootstrapError("could not list restic snapshots after pruning")
    log.info("%s", listing.stdout.strip())
