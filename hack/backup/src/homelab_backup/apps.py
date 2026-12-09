"""backup-apps: zigbee2mqtt and mosquitto data, streamed pod -> restic (no plaintext on disk)."""

from __future__ import annotations

from dataclasses import dataclass

from homelab_backup import config, kubeconfig, restic
from homelab_backup.session import Session
from homelab_bootstrap.console import log

NAMESPACE = "zigbee2mqtt"


@dataclass(frozen=True)
class Target:
    deployment: str
    container: str
    directory: str
    filename: str  # restic's stdin filename: the restore side (bootstrap `appdata`) dumps this path


TARGETS = (
    Target("zigbee2mqtt", "zigbee2mqtt", "/app/data", "zigbee2mqtt-data.tar"),
    Target("mosquitto", "mosquitto", "/mosquitto/data", "mosquitto-data.tar"),
)


def backup_apps(session: Session) -> None:
    runner = session.runner
    env = restic.environment(session, config.REPO_APPS)
    kube = kubeconfig.mint(session, config.K8S_ROLE_APPS, NAMESPACE)
    restic.ensure_repo(runner, env)
    for target in TARGETS:
        exec_base = [
            "kubectl", "-n", NAMESPACE, "exec", f"deploy/{target.deployment}",
            "-c", target.container, "--",
        ]  # fmt: skip
        runner.run(*exec_base, "true", env=kube)  # fail before restic if exec is not allowed
        log.info("backing up %s", target.deployment)
        restic.backup_stream(
            runner, env, [*exec_base, "tar", "cf", "-", "-C", target.directory, "."], kube,
            filename=target.filename, tags=["app", target.deployment],
        )  # fmt: skip
    restic.prune(runner, env, "app")
