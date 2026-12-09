"""Required local tools: find what is missing and, with the operator's consent, install it.

Two kinds of tool:
  - mise-managed (tofu, kubectl, helm, restic, rclone): pinned in .mise.toml, identical on macOS
    and Linux. We never install these ourselves, only say how.
  - system packages (gpg, openssh, openssl): not distributable through mise. Detected per OS
    (macOS -> Homebrew, Linux -> apt) and installed only after an explicit y/N.
"""

from __future__ import annotations

import os
import platform
from collections.abc import Callable
from dataclasses import dataclass

from homelab_bootstrap.console import log, show
from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.guided import Guide
from homelab_bootstrap.proc import Runner

MISE_TOOLS = ("tofu", "kubectl", "helm", "restic", "rclone")
SSH_TOOLS = ("ssh", "ssh-keyscan", "ssh-keygen", "ssh-agent", "ssh-add")
SYSTEM_TOOLS = ("gpg", *SSH_TOOLS, "openssl")
REQUIRED_TOOLS = (*SYSTEM_TOOLS, *MISE_TOOLS)

# tool -> package, per package manager
PACKAGES: dict[str, dict[str, str]] = {
    "brew": {"gpg": "gnupg", "openssl": "openssl@3", **dict.fromkeys(SSH_TOOLS, "openssh")},
    "apt": {"gpg": "gnupg", "openssl": "openssl", **dict.fromkeys(SSH_TOOLS, "openssh-client")},
}
MISE_HINT = (
    "mise-managed tools: run `mise install`, and make sure mise is active in this shell "
    '(`eval "$(mise activate zsh)"` in ~/.zshrc) or start the tool with `mise exec -- …`'
)


@dataclass(frozen=True)
class InstallPlan:
    manager: str
    argv: tuple[str, ...]

    def display(self) -> str:
        return " ".join(self.argv)


def packages_for(manager: str, tools: list[str]) -> list[str]:
    table = PACKAGES[manager]
    return list(dict.fromkeys(table[tool] for tool in tools if tool in table))


def install_plan(
    runner: Runner,
    tools: list[str],
    *,
    system: str | None = None,
    is_root: Callable[[], bool] = lambda: os.geteuid() == 0,
) -> InstallPlan | None:
    """The package-manager command for this OS, or None when it can't be done automatically."""
    system = system or platform.system()
    if system == "Darwin" and runner.which("brew"):
        packages = packages_for("brew", tools)
        return InstallPlan("brew", ("brew", "install", *packages)) if packages else None
    if system == "Linux" and runner.which("apt-get"):
        packages = packages_for("apt", tools)
        if not packages:
            return None
        if is_root():
            prefix: tuple[str, ...] = ()
        elif runner.which("sudo"):
            prefix = ("sudo",)
        else:
            return None
        return InstallPlan("apt", (*prefix, "apt-get", "install", "-y", *packages))
    return None


def missing_tools(runner: Runner) -> list[str]:
    return [tool for tool in REQUIRED_TOOLS if runner.which(tool) is None]


def explain(missing: list[str]) -> str:
    parts = [f"missing tools: {', '.join(missing)}"]
    if any(tool in MISE_TOOLS for tool in missing):
        parts.append(MISE_HINT)
    if any(tool in SYSTEM_TOOLS for tool in missing):
        parts.append(
            "system tools: install gnupg, openssh and openssl with your package manager "
            "(macOS: `brew install gnupg openssh openssl@3`; Debian/Ubuntu: "
            "`sudo apt-get install gnupg openssh-client openssl`)"
        )
    return "\n  ".join(parts)


def ensure(runner: Runner, guide: Guide, *, system: str | None = None) -> None:
    """Return when every required tool is on PATH; otherwise offer the install or raise."""
    missing = missing_tools(runner)
    if not missing:
        return
    installable = [tool for tool in missing if tool in SYSTEM_TOOLS]
    plan = install_plan(runner, installable, system=system) if installable else None
    if plan is not None:
        names = ", ".join(installable)
        show(f"\nMissing system tools: {names}\nThis will run:\n\n    {plan.display()}\n")
        if guide.confirm(f"Install with {plan.manager} now?"):
            # Operator-machine prerequisite only (nothing in the lab changes), so it also runs
            # in --plan mode — after the explicit confirmation above.
            result = runner.run_attached(*plan.argv)
            if not result.ok:
                raise ConfigurationError(f"{plan.display()} failed (exit {result.returncode})")
            missing = missing_tools(runner)
            if not missing:
                log.info("ok: required tools are installed")
                return
        else:
            log.info("not installing; continuing would fail the tool check")
    raise ConfigurationError(explain(missing))
