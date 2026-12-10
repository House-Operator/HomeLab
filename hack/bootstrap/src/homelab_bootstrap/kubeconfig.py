"""Export the cluster's admin kubeconfig from the tofu state in R2 to a private file.

The kubeconfig is an output of the tofu state (stored in R2, encrypted with the state passphrase).
`KubeconfigExporter` reads it under the HomeLab lock (the caller holds it, so an apply that is
replacing the kubeconfig has finished), checks that it really is a kubeconfig, and writes it with
mode 0600 through a temporary file in the same directory (never a half-written credential).

The content never reaches a log (it is registered with the redactor) and never an argv.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from homelab_bootstrap import cluster
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.state import SYNCED_MARKERS, write_atomic

DEFAULT_DESTINATION = Path.home() / ".kube" / "homelab-prod.yaml"
ENV_NAME = "KUBECONFIG"
REQUIRED_LISTS = ("clusters", "users", "contexts")


def validate(text: str) -> None:
    """Refuse anything that is not a usable kubeconfig (an empty output, an error message)."""
    try:
        document: object = YAML(typ="safe").load(text)  # pyright: ignore[reportUnknownMemberType]
    except YAMLError:
        raise ConfigurationError("the state's kubeconfig output is not valid YAML") from None
    if not isinstance(document, dict):
        raise ConfigurationError("the state's kubeconfig output is not a kubeconfig")
    config = cast("dict[str, object]", document)
    if config.get("kind") != "Config":
        raise ConfigurationError("the state's kubeconfig output is not a kubeconfig")
    for key in REQUIRED_LISTS:
        entries = config.get(key)
        if not isinstance(entries, list) or not entries:
            raise ConfigurationError(f"the state's kubeconfig has no '{key}'")


@dataclass(frozen=True)
class Destination:
    """Where the kubeconfig goes, and the rules for a safe target."""

    path: Path

    @property
    def resolved(self) -> Path:
        return self.path.expanduser()

    def check(self) -> None:
        target = self.resolved
        if any(marker in str(target.parent.resolve()).lower() for marker in SYNCED_MARKERS):
            raise ConfigurationError(
                "the kubeconfig must not be written inside a cloud-synced folder"
            )
        if target.is_symlink():
            raise ConfigurationError(f"{target} is a symlink; refusing to write a credential there")
        if target.exists() and not target.is_file():
            raise ConfigurationError(f"{target} exists and is not a file")

    def write(self, text: str) -> Path:
        self.check()
        target = self.resolved
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_atomic(target, text, 0o600)
        return target


class KubeconfigExporter:
    """Reads the kubeconfig output from the R2 state and saves it to a Destination."""

    def __init__(self, ctx: Context, destination: Destination) -> None:
        self._ctx = ctx
        self._destination = destination

    def export(self) -> Path:
        self._ctx.kubeconfig = None
        session = cluster.open_tofu(self._ctx, read_only=True)
        cluster.fetch_kubeconfig(self._ctx, session)
        source = self._ctx.kubeconfig
        if source is None:
            raise ConfigurationError(
                "no kubeconfig in the tofu state: has the cluster been created?"
            )
        text = source.read_text()
        validate(text)
        return self._destination.write(text)


def usage_hint(path: Path, current: str | None) -> str:
    """What to tell the operator: a child process cannot set the variable of their shell."""
    home = Path.home()
    shown = f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
    lines = [f"\nsaved the cluster kubeconfig to {shown} (mode 0600).\n"]
    if current and str(path) in current.split(":"):
        lines.append(f"{ENV_NAME} already includes it: kubectl will use it.")
    else:
        lines += [
            "Use it in this shell (copy and run):",
            f"    export {ENV_NAME}={shown}",
            "",
            "or together with your other kubeconfigs:",
            f'    export {ENV_NAME}="${{{ENV_NAME}:-$HOME/.kube/config}}:{shown}"',
            "",
            "Put the export in ~/.zshrc / ~/.bashrc to keep it. Check: kubectl get nodes",
        ]
    lines.append("The file is a cluster-admin credential: do not commit or sync it.")
    return "\n".join(lines)
