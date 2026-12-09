"""Fail before touching anything: tools, reachability, R2/restic credentials, GitHub App."""

from __future__ import annotations

import socket
from pathlib import Path

from homelab_bootstrap import r2
from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.github import GitHubClient
from homelab_bootstrap.inputs import Inputs
from homelab_bootstrap.proc import Runner

REQUIRED_TOOLS = (
    "gpg", "ssh", "ssh-keyscan", "ssh-keygen", "ssh-agent", "ssh-add", "openssl",
    "tofu", "kubectl", "helm", "restic", "rclone",
)  # fmt: skip
HINT = "install the tools pinned in .mise.toml (`mise install`) plus gpg, openssh, openssl, rclone"
PROXMOX_PORTS = (22, 8006)


def check_tools(runner: Runner) -> list[str]:
    return [tool for tool in REQUIRED_TOOLS if runner.which(tool) is None]


def reachable(host: str, port: int, timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_repo_state(runner: Runner, repo: Path) -> None:
    """Show which commit the tool is about to deploy from, and warn about a dirty tree."""
    head = runner.run("git", "-C", str(repo), "rev-parse", "--short", "HEAD", check=False)
    dirty = runner.run("git", "-C", str(repo), "status", "--porcelain", check=False)
    log.info("repository at %s", head.stdout.strip() or "(unknown commit)")
    if dirty.stdout.strip():
        log.warning("the working tree has uncommitted changes; they will be deployed")


def preflight(runner: Runner, inputs: Inputs, repo: Path, github: GitHubClient) -> None:
    problems: list[str] = []
    missing = check_tools(runner)
    if missing:
        problems.append(f"missing tools: {', '.join(missing)} — {HINT}")
    if not (repo / "tofu/clusters/prod").is_dir():
        problems.append(f"{repo} is not a HomeLab checkout (tofu/clusters/prod not found)")
    problems.extend(
        f"Proxmox is not reachable on port {port}"
        for port in PROXMOX_PORTS
        if not reachable(inputs.proxmox.host, port)
    )
    if problems:
        raise ConfigurationError("preflight failed:\n  " + "\n  ".join(problems))

    for repository in (r2.REPO_CLUSTER, r2.REPO_APPS):
        state = r2.check_repo(runner, inputs, repository)
        if state in ("wrong-password", "error"):
            raise ConfigurationError(
                f"cannot open the restic repository '{repository}' in R2 ({state}); "
                "check the r2.* and restic.password values"
            )
        log.info("restic %s: %s", repository, "ok" if state == "ok" else "not created yet")
    try:
        github.installation_token()
    except BootstrapError as error:
        raise ConfigurationError(f"GitHub App credentials were rejected: {error}") from None
    log.info("preflight ok")
