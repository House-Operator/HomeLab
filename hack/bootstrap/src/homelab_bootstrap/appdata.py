"""App data from restic-apps back into the PVCs (z2m must not start on an empty /app/data)."""

from __future__ import annotations

import io
import tarfile
import time
import zipfile
from dataclasses import dataclass

from homelab_bootstrap import r2
from homelab_bootstrap.cluster import kube_env, kubectl, wait_for_api
from homelab_bootstrap.console import log
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.proc import Result


@dataclass(frozen=True)
class AppData:
    deployment: str
    container: str  # a container that has the PVC mounted and tar (zigbee2mqtt: the init one)
    fallback_container: str
    directory: str
    marker: str  # a path whose existence proves the data is already there
    tags: str
    archives: tuple[str, ...]  # names inside the snapshot, newest format first


# backup-apps stores Zigbee2MQTT's own backup zip. Older snapshots (and Mosquitto's, which is no
# longer backed up) are tar streams, so both are understood.
APPS = (
    AppData(
        "zigbee2mqtt", "wait-for-data", "zigbee2mqtt", "/app/data",
        "/app/data/database.db", "app,zigbee2mqtt",
        ("/zigbee2mqtt-backup.zip", "/zigbee2mqtt-data.tar"),
    ),
    AppData(
        "mosquitto", "mosquitto", "mosquitto", "/mosquitto/data",
        "", "app,mosquitto", ("/mosquitto-data.tar",),
    ),
)  # fmt: skip
NAMESPACE = "zigbee2mqtt"
# Mounted read-only from git (ConfigMap / SealedSecret): never restored from a backup.
GIT_OWNED = frozenset({"configuration.yaml", "secret.yaml", "automations.yaml"})
FILE_MODE = 0o644
DIR_MODE = 0o755
APP_UID = 1000


def zip_to_tar(raw: bytes) -> bytes:
    """Zigbee2MQTT's backup zip as a tar stream, minus the files owned by git."""
    out = io.BytesIO()
    try:
        with (
            zipfile.ZipFile(io.BytesIO(raw)) as archive,
            tarfile.open(fileobj=out, mode="w") as tar,
        ):
            for entry in archive.infolist():
                if ".." in entry.filename.split("/") or entry.filename.startswith("/"):
                    raise BootstrapError("unsafe path in the Zigbee2MQTT backup")
                name = entry.filename.removeprefix("./")
                if not name or name in GIT_OWNED:
                    continue
                info = tarfile.TarInfo(name.rstrip("/"))
                info.mtime = time.mktime((*entry.date_time, 0, 0, -1))
                info.uid = info.gid = APP_UID
                if entry.is_dir():
                    info.type, info.mode = tarfile.DIRTYPE, DIR_MODE
                    tar.addfile(info)
                else:
                    data = archive.read(entry)
                    info.size, info.mode = len(data), FILE_MODE
                    tar.addfile(info, io.BytesIO(data))
    except zipfile.BadZipFile:
        raise BootstrapError("the Zigbee2MQTT backup in restic is not a valid zip") from None
    return out.getvalue()


def _latest_archive(ctx: Context, app: AppData) -> str:
    """Which of the app's archive names the newest snapshot actually holds."""
    if len(app.archives) == 1:
        return app.archives[0]
    listing = ctx.runner.run(
        "restic", "ls", "--retry-lock", r2.LOCK_WAIT, "latest", "--tag", app.tags,
        env=r2.restic_env(ctx.inputs, r2.REPO_APPS),
    ).stdout.splitlines()  # fmt: skip
    for name in app.archives:
        if name in listing:
            return name
    raise BootstrapError(f"the newest {app.deployment} snapshot has none of {app.archives}")


def _exec(ctx: Context, app: AppData, container: str, *command: str, check: bool = False) -> Result:
    return kubectl(
        ctx,
        "-n",
        NAMESPACE,
        "exec",
        f"deploy/{app.deployment}",
        "-c",
        container,
        "--",
        *command,
        check=check,
    )


def _present(ctx: Context, app: AppData) -> bool:
    for container in (app.container, app.fallback_container):
        if app.marker:
            result = _exec(ctx, app, container, "test", "-f", app.marker)
        else:  # mosquitto: any file in the directory means it already holds state
            result = _exec(ctx, app, container, "sh", "-c", f'[ -n "$(ls -A {app.directory})" ]')
        if result.ok:
            return True
    return False


def restore_app_data(ctx: Context) -> None:
    if ctx.plan_only:
        log.info("[plan] would restore app data from restic-apps if the PVCs are empty")
        return
    wait_for_api(ctx)
    for app in APPS:
        if not r2.has_snapshot(ctx.runner, ctx.inputs, r2.REPO_APPS, app.tags):
            log.info("skip: no %s snapshot in restic-apps", app.deployment)
            continue
        if _present(ctx, app):
            log.info("ok: %s data present", app.deployment)
            continue
        ready = _exec(ctx, app, app.container, "true")
        if not ready.ok:
            raise BootstrapError(f"{app.deployment}: container {app.container} is not running yet")
        log.info("restoring %s data from R2", app.deployment)
        archive = _latest_archive(ctx, app)
        extract = [
            "kubectl", "-n", NAMESPACE, "exec", "-i", f"deploy/{app.deployment}",
            "-c", app.container, "--", "tar", "xf", "-", "-C", app.directory,
        ]  # fmt: skip
        if archive.endswith(".zip"):
            dumped = ctx.runner.run(
                "restic", "dump", "--retry-lock", r2.LOCK_WAIT, "latest", archive,
                "--tag", app.tags, env=r2.restic_env(ctx.inputs, r2.REPO_APPS),
            )  # fmt: skip
            kubectl(ctx, *extract[1:], input_bytes=zip_to_tar(dumped.stdout_bytes), mutating=True)
            continue
        ctx.runner.pipe(
            ["restic", "dump", "--retry-lock", r2.LOCK_WAIT, "latest", archive, "--tag", app.tags],
            extract,
            producer_env=r2.restic_env(ctx.inputs, r2.REPO_APPS),
            consumer_env=kube_env(ctx),
        )  # fmt: skip
