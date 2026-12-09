"""App data from restic-apps back into the PVCs (z2m must not start on an empty /app/data)."""

from __future__ import annotations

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
    archive: str


APPS = (
    AppData(
        "zigbee2mqtt", "wait-for-data", "zigbee2mqtt", "/app/data",
        "/app/data/database.db", "app,zigbee2mqtt", "/zigbee2mqtt-data.tar",
    ),
    AppData(
        "mosquitto", "mosquitto", "mosquitto", "/mosquitto/data",
        "", "app,mosquitto", "/mosquitto-data.tar",
    ),
)  # fmt: skip
NAMESPACE = "zigbee2mqtt"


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
        ctx.runner.pipe(
            ["restic", "dump", "latest", app.archive, "--tag", app.tags],
            ["kubectl", "-n", NAMESPACE, "exec", "-i", f"deploy/{app.deployment}",
             "-c", app.container, "--", "tar", "xf", "-", "-C", app.directory],
            producer_env=r2.restic_env(ctx.inputs, r2.REPO_APPS),
            consumer_env=kube_env(ctx),
        )  # fmt: skip
