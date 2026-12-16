"""The ordered pipeline. Each phase is observe → compare → act, so any subset can be re-run."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import cast

from homelab_bootstrap import appdata, cluster, preflight, proxmox, runner_lxc, vault
from homelab_bootstrap.console import log, section
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.github import GitHubClient

PHASE_NAMES = (
    "preflight",
    "proxmox",
    "runner",
    "infrastructure",
    "platform",
    "vault",
    "appdata",
    "verify",
)
OFFLINE_PHASES = frozenset({"preflight", "platform", "vault", "appdata", "verify"})  # no SSH needed


@dataclass
class Pipeline:
    ctx: Context
    github: GitHubClient
    vault_credentials: vault.Credentials | None = None

    def preflight(self) -> None:
        preflight.preflight(self.ctx.runner, self.ctx.inputs, self.ctx.repo, self.github)
        preflight.check_repo_state(self.ctx.runner, self.ctx.repo)

    def proxmox(self) -> None:
        proxmox.guided_host_prep(self.ctx)
        proxmox.ensure_api_token(self.ctx)
        proxmox.ensure_gpu_mapping(self.ctx)
        proxmox.ensure_usb_mappings(self.ctx)
        proxmox.ensure_usb_mapping_sync(self.ctx)
        proxmox.ensure_template(self.ctx)

    def runner(self) -> None:
        runner_lxc.ensure_runner(self.ctx, self.github)

    def infrastructure(self) -> None:
        if self.ctx.api_token is None:
            self.ctx.api_token = self.ctx.inputs.proxmox.api_token
        cluster.apply_infrastructure(self.ctx)

    def platform(self) -> None:
        cluster.require_kubeconfig(self.ctx)
        cluster.bootstrap_platform(self.ctx)

    def vault(self) -> None:
        cluster.require_kubeconfig(self.ctx)
        self.vault_credentials = vault.ensure_vault(self.ctx)
        vault.sync_generated_secrets(self.ctx, self.vault_credentials)

    def appdata(self) -> None:
        cluster.require_kubeconfig(self.ctx)
        appdata.restore_app_data(self.ctx)

    def verify(self) -> None:
        cluster.require_kubeconfig(self.ctx)
        problems = verify_cluster(self.ctx, self.github)
        if problems:
            raise BootstrapError("verification found problems:\n  " + "\n  ".join(problems))
        log.info("verification ok")

    def steps(self) -> dict[str, Callable[[], None]]:
        return {name: getattr(self, name) for name in PHASE_NAMES}


def verify_cluster(ctx: Context, github: GitHubClient) -> list[str]:
    problems: list[str] = []
    nodes = cluster.kubectl(ctx, "get", "nodes", "-o", "json").stdout
    items = cast(list[dict[str, object]], json.loads(nodes).get("items", []))
    not_ready = [
        cast(dict[str, str], i["metadata"])["name"]
        for i in items
        if not any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in cast(list[dict[str, str]], cast(dict[str, object], i["status"])["conditions"])
        )
    ]
    if not_ready or not items:
        problems.append(f"nodes not Ready: {', '.join(not_ready) or 'none registered'}")
    state = vault.status(ctx)
    if state is None or state.get("sealed") is not False:
        problems.append("Vault is not unsealed")
    if not github.runner_online(ctx.inputs.runner.hostname):
        problems.append(f"GitHub runner '{ctx.inputs.runner.hostname}' is not online")
    apps = cluster.kubectl(
        ctx, "-n", "argocd", "get", "applications.argoproj.io", "-o", "json", check=False
    )
    if apps.ok:
        listed = cast(list[dict[str, object]], json.loads(apps.stdout).get("items", []))
        log.info(
            "Argo CD applications: %d (Healthy ones settle as sync waves complete)", len(listed)
        )
    return problems


def select(requested: Sequence[str]) -> list[str]:
    unknown = [name for name in requested if name not in PHASE_NAMES]
    if unknown:
        raise ConfigurationError(
            f"unknown phase(s): {', '.join(unknown)}; known: {', '.join(PHASE_NAMES)}"
        )
    return [name for name in PHASE_NAMES if not requested or name in requested]


def run(pipeline: Pipeline, requested: Sequence[str]) -> None:
    steps = pipeline.steps()
    for name in select(requested):
        with section(name):
            steps[name]()
