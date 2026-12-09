"""Facts read from the repository (chart versions, manifest paths) instead of hard-coding them."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ruamel.yaml import YAML

from homelab_bootstrap.errors import ConfigurationError


@dataclass(frozen=True)
class Chart:
    repo_url: str
    name: str
    version: str


def load_yaml(path: Path) -> dict[str, object]:
    loaded: object = YAML(typ="safe").load(path.read_text())  # pyright: ignore[reportUnknownMemberType]
    if not isinstance(loaded, dict):
        raise ConfigurationError(f"{path} is not a YAML mapping")
    return cast(dict[str, object], loaded)


def chart_of(application: Path) -> Chart:
    """The Helm chart an Argo CD Application installs (first source that names a chart)."""
    spec = cast(dict[str, object], load_yaml(application).get("spec", {}))
    sources = spec.get("sources") or [spec.get("source")]
    for source in cast(list[object], sources):
        if isinstance(source, dict):
            fields = cast(dict[str, object], source)
            if "chart" in fields:
                return Chart(
                    str(fields["repoURL"]), str(fields["chart"]), str(fields["targetRevision"])
                )
    raise ConfigurationError(f"no Helm chart source in {application}")


def gateway_crds(repo: Path) -> Path:
    found = sorted(
        (repo / "k8s/infra/network/gateway-api-crds/manifests").glob("standard-install-*.yaml")
    )
    if not found:
        raise ConfigurationError("Gateway API CRD manifest not found in the repository")
    return found[-1]


def gateway_version(manifest: Path) -> str:
    return manifest.stem.removeprefix("standard-install-")
