"""The gh-runner LXC on Proxmox: create, converge, install, register.

Idempotent by construction: `pct status/config` decide whether to create or `pct set`; each
in-container step has its own check; registration is skipped when the runner is already online
at GitHub. A running runner is never recreated.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from collections.abc import Callable

from homelab_bootstrap.console import ask_hidden, log
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.github import GitHubClient
from homelab_bootstrap.proc import Result
from homelab_bootstrap.redact import REDACTOR

RUNNER_USER = "runner"
RUNNER_DIR = "/opt/runner"
HOOK_DIR = "/opt/actions-runner-hooks"
HOOK_PATH = f"{HOOK_DIR}/job-started.sh"
COMPLETED_HOOK_PATH = f"{HOOK_DIR}/job-completed.sh"
STATE_DIR = "/opt/homelab/state"
LABELS = "self-hosted,homelab"
PACKAGES = [
    "git", "curl", "ca-certificates", "jq", "unzip", "sudo", "gnupg", "xz-utils",
    "libicu-dev", "openssl",
    # Docker: renovatebot/github-action and the app repos' image builds run on this runner
    "docker.io", "docker-buildx", "containerd",
]  # fmt: skip
BUILDX_CACHE = "/opt/buildx-cache"


def parse_config(text: str) -> dict[str, str]:
    """`pct config` output ("key: value" lines) as a dict."""
    pairs = (line.partition(":") for line in text.splitlines())
    return {key: value.strip() for key, _, value in pairs if key and not key.startswith("#")}


def nic_config(ctx: Context, index: int) -> str:
    nic = ctx.inputs.runner.nics[index]
    parts = [f"name=eth{index}", f"bridge={ctx.inputs.proxmox.bridge}"]
    if nic.vlan is not None:
        parts.append(f"tag={nic.vlan}")
    if nic.firewall:
        parts.append("firewall=1")
    parts.append(f"ip={nic.ip}")
    if nic.gateway:
        parts.append(f"gw={nic.gateway}")
    return ",".join(parts)


def desired_config(ctx: Context) -> dict[str, str]:
    """Only the settings the tool manages; anything else on the container is left alone."""
    runner = ctx.inputs.runner
    wanted = {
        "hostname": runner.hostname,
        "cores": str(runner.cores),
        "memory": str(runner.memory_mb),
        "swap": str(runner.swap_mb),
        "onboot": "1",
        "features": runner.features,
        "tags": ";".join(runner.tags),
    }
    if runner.dns:
        wanted["nameserver"] = " ".join(runner.dns)
    for index in range(len(runner.nics)):
        wanted[f"net{index}"] = nic_config(ctx, index)
    return wanted


NET_KEYS = (("name", ""), ("bridge", ""), ("tag", ""), ("firewall", "0"), ("ip", ""), ("gw", ""))


def _normalise(key: str, value: str) -> str:
    if key == "features":
        return ",".join(sorted(value.split(",")))
    if key == "tags":
        return ";".join(sorted(t for t in value.replace(",", ";").split(";") if t))
    if key.startswith("net"):  # Proxmox adds hwaddr, type…; compare only what we manage
        parts = dict(p.split("=", 1) for p in value.split(",") if "=" in p)
        return ",".join(f"{k}={parts.get(k, default)}" for k, default in NET_KEYS)
    if key == "nameserver":
        return " ".join(value.split())
    return value.strip()


def converge_container(ctx: Context) -> None:
    runner, shell = ctx.inputs.runner, ctx.shell
    vmid = str(runner.vmid)
    wanted = desired_config(ctx)
    status = shell.sh("pct", "status", vmid, check=False)
    if status.ok:
        current = parse_config(shell.sh("pct", "config", vmid).stdout)
        _guard_identity(ctx, current)
        drift = {
            k: v for k, v in wanted.items() if _normalise(k, current.get(k, "")) != _normalise(k, v)
        }
        if drift:
            log.info("LXC %s: converging %s", vmid, ", ".join(sorted(drift)))
            args: list[str] = []
            for key, value in drift.items():
                args += [f"--{key}", value]
            shell.sh("pct", "set", vmid, *args, mutating=True)
    else:
        create = ["--rootfs", f"{ctx.inputs.proxmox.rootfs_storage}:{runner.disk_gb}"]
        for key, value in wanted.items():
            create += [f"--{key}", value]
        shell.sh(
            "pct", "create", vmid, runner.template, *create,
            "--unprivileged", "1", "--ostype", "debian", "--start", "1",
            mutating=True,
        )  # fmt: skip
    if "status: running" not in shell.sh("pct", "status", vmid, check=False).stdout:
        shell.sh("pct", "start", vmid, mutating=True)


def _guard_identity(ctx: Context, current: dict[str, str]) -> None:
    """Refuse to adopt a container that is clearly something else."""
    expected = ctx.inputs.runner.hostname
    if current.get("hostname") not in (None, expected) and "hostname" in current:
        raise BootstrapError(
            f"VMID {ctx.inputs.runner.vmid} exists with a different hostname; refusing to touch it"
        )


def exec_in(ctx: Context, script: str, *, mutating: bool = True, check: bool = True) -> Result:
    """Run a bash script inside the container, script on stdin (never on a command line)."""
    vmid = str(ctx.inputs.runner.vmid)
    return ctx.shell.run(
        f"pct exec {vmid} -- bash -se", input_text=script, mutating=mutating, check=check
    )


def probe(ctx: Context, test: str) -> bool:
    return exec_in(ctx, test, mutating=False, check=False).ok


def install_base(ctx: Context) -> bool:
    """Packages, users and directories. True if the runner's group membership changed."""
    packages = " ".join(PACKAGES)
    if not probe(ctx, f"dpkg -s {packages} >/dev/null 2>&1"):
        exec_in(
            ctx,
            "export DEBIAN_FRONTEND=noninteractive\n"
            f"apt-get update -qq && apt-get install -y -qq --no-install-recommends {packages}\n",
        )
    if not probe(ctx, f"id {RUNNER_USER} >/dev/null 2>&1"):
        exec_in(ctx, f"useradd --create-home --shell /bin/bash {RUNNER_USER}\n")
    state = shlex.quote(STATE_DIR)
    owned = f'test "$(stat -c %U {state})" = {RUNNER_USER}'
    if not probe(ctx, owned):
        exec_in(ctx, f"install -d -o {RUNNER_USER} -g {RUNNER_USER} -m 0700 {state}\n")
    if not probe(ctx, f"test -d {BUILDX_CACHE}"):
        exec_in(ctx, f"install -d -o {RUNNER_USER} -g {RUNNER_USER} -m 0755 {BUILDX_CACHE}\n")
    if probe(ctx, f"id -nG {RUNNER_USER} | grep -qw docker"):
        return False
    exec_in(ctx, f"usermod -aG docker {RUNNER_USER}\n")
    return True


INSTALL_RUNNER = f"""
set -euo pipefail
api=https://api.github.com/repos/actions/runner/releases/latest
meta="$(curl -fsSL "$api")"
version="$(jq -r '.tag_name | ltrimstr("v")' <<<"$meta")"
asset="actions-runner-linux-x64-$version.tar.gz"
digest="$(jq -r --arg a "$asset" '.assets[] | select(.name==$a) | .digest' <<<"$meta")"
digest="${{digest#sha256:}}"
case "$digest" in ""|null) echo "no published digest for $asset" >&2; exit 1;; esac
install -d -o {RUNNER_USER} -g {RUNNER_USER} -m 0755 {RUNNER_DIR}
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/runner.tgz" "https://github.com/actions/runner/releases/download/v$version/$asset"
echo "$digest  $tmp/runner.tgz" | sha256sum -c - >/dev/null
tar -xzf "$tmp/runner.tgz" -C {RUNNER_DIR}
chown -R {RUNNER_USER}:{RUNNER_USER} {RUNNER_DIR}
{RUNNER_DIR}/bin/installdependencies.sh >/dev/null
"""


def install_runner_binaries(ctx: Context) -> None:
    if probe(ctx, f"test -x {RUNNER_DIR}/config.sh"):
        return
    exec_in(ctx, INSTALL_RUNNER)


def install_hook(ctx: Context) -> bool:
    """Root-owned runner hooks; True when a runner restart is needed to pick one up.

    job-started: fork-PR guard (mandatory for a public repo).
    job-completed: reclaims RAM/disk the job left behind (best effort, never fails a job).
    """
    changed = False
    for script, path, env_var in (
        ("runner-job-started-hook.sh", HOOK_PATH, "ACTIONS_RUNNER_HOOK_JOB_STARTED"),
        ("runner-job-completed-hook.sh", COMPLETED_HOOK_PATH, "ACTIONS_RUNNER_HOOK_JOB_COMPLETED"),
    ):
        source = (ctx.repo / "scripts" / script).read_text()
        # Compare by content hash so an updated script is re-installed, an identical one is not.
        digest = hashlib.sha256(source.encode()).hexdigest()
        if not probe(ctx, f'test "$(sha256sum {path} | cut -d" " -f1)" = {digest}'):
            exec_in(
                ctx,
                f"install -d -o root -g root -m 0755 {HOOK_DIR}\n"
                f"cat > {path} <<'HOMELAB_HOOK_EOF'\n{source}\nHOMELAB_HOOK_EOF\n"
                f"chown root:root {path}; chmod 0755 {path}\n",
            )
        env_line = f"{env_var}={path}"
        if not probe(ctx, f"grep -qxF {shlex.quote(env_line)} {RUNNER_DIR}/.env"):
            exec_in(ctx, f"echo {shlex.quote(env_line)} >> {RUNNER_DIR}/.env\n")
            changed = True
    return changed


def registration_token(ctx: Context, github: GitHubClient, prompt: Callable[[str], str]) -> str:
    try:
        return github.registration_token()
    except BootstrapError:
        log.info("The GitHub App cannot mint a runner registration token (permission missing?).")
        if not ctx.guide.interactive:
            raise
        token = prompt("Paste a runner registration token (input hidden): ").strip()
        if not re.fullmatch(r"[A-Za-z0-9]{20,}", token):
            raise BootstrapError("that does not look like a registration token") from None
        REDACTOR.register(token)
        return token


def register(
    ctx: Context,
    github: GitHubClient,
    prompt: Callable[[str], str] = ask_hidden,
    *,
    restart_needed: bool = False,
) -> None:
    runner, gh = ctx.inputs.runner, ctx.inputs.github
    service = f"actions.runner.{gh.org}.{runner.hostname}.service"
    configured = probe(ctx, f"test -f {RUNNER_DIR}/.runner")
    if configured and not restart_needed and github.runner_online(runner.hostname):
        log.info("ok: runner %s is registered and online", runner.hostname)
        return
    if ctx.plan_only:
        log.info("[plan] would register runner %s", runner.hostname)
        return
    if not configured:
        token = registration_token(ctx, github, prompt)
        # The token is exported to a one-shot config.sh via stdin script; never argv.
        exec_in(
            ctx,
            "set -euo pipefail\n"
            f"cd {RUNNER_DIR}\n"
            f"export ACTIONS_RUNNER_INPUT_TOKEN={shlex.quote(token)}\n"
            f"sudo -E -u {RUNNER_USER} ./config.sh --unattended --replace "
            f"--url https://github.com/{gh.org} --name {shlex.quote(runner.hostname)} "
            f"--labels {LABELS} --disableupdate >/dev/null\n",
        )
    if not probe(ctx, f"systemctl is-active --quiet {service}"):
        exec_in(
            ctx,
            f"cd {RUNNER_DIR}\n"
            f"[ -f /etc/systemd/system/{service} ] || ./svc.sh install {RUNNER_USER}\n"
            f"systemctl daemon-reload; systemctl enable --now {service}\n",
        )
    elif restart_needed:
        exec_in(ctx, f"systemctl restart {service}\n")  # pick up the new hook setting


def ensure_runner(ctx: Context, github: GitHubClient) -> None:
    converge_container(ctx)
    if ctx.plan_only:
        return
    group_changed = install_base(ctx)
    install_runner_binaries(ctx)
    hook_changed = install_hook(ctx)
    register(ctx, github, restart_needed=hook_changed or group_changed)
