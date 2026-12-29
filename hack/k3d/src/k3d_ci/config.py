"""Static configuration: repository layout, pinned components, CI refs and timings."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, PositiveInt, ValidationError, field_validator

from k3d_ci.errors import ConfigurationError
from k3d_ci.yamlio import get_in, load_documents

ARGOCD_NAMESPACE = "argocd"
ROOT_APPLICATION = "root"
EXPECT_ANNOTATION = "k3d-validate.homelab/expect"
HOMELAB_REPO_SUFFIX = "HomeLab.git"
CI_REF_PREFIX = "ci/k3d/"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


@dataclass(frozen=True)
class RepoLayout:
    """Well-known paths inside a HomeLab checkout (or a mirror worktree of it)."""

    root: Path

    @property
    def k3d_dir(self) -> Path:
        return self.root / "hack" / "k3d"

    @property
    def k3d_config(self) -> Path:
        return self.k3d_dir / "k3d.yaml"

    @property
    def policies_dir(self) -> Path:
        return self.k3d_dir / "policies"

    @property
    def state_file(self) -> Path:
        return self.k3d_dir / ".state.json"

    @property
    def k8s_dir(self) -> Path:
        return self.root / "k8s"

    @property
    def root_app(self) -> Path:
        return self.k8s_dir / "clusters" / "prod" / "root.yaml"

    @property
    def project(self) -> Path:
        return self.k8s_dir / "clusters" / "prod" / "project.yaml"

    @property
    def gateway_api_crds(self) -> Path:
        return self.k8s_dir / "infra" / "network" / "gateway-api-crds" / "manifests"

    def controller_unit(self, unit: str) -> Path:
        """k8s/infra/controllers/<unit>/, the directory of a controller's Application."""
        return self.k8s_dir / "infra" / "controllers" / unit


class ClusterConfig(_Frozen):
    """The k3d cluster described by hack/k3d/k3d.yaml."""

    name: str
    config_file: Path

    @property
    def kube_context(self) -> str:
        """Every kubectl/helm/kubeseal/API call is pinned to this context, never the current one."""
        return f"k3d-{self.name}"

    @classmethod
    def load(cls, config_file: Path) -> ClusterConfig:
        documents = load_documents(config_file)
        name = get_in(documents[0], "metadata", "name") if documents else None
        if not isinstance(name, str) or not name:
            raise ConfigurationError(f"{config_file}: metadata.name (the cluster name) is missing")
        return cls(name=name, config_file=config_file)


class HelmChart(_Frozen):
    """A Helm release to install with `helm upgrade --install`."""

    release: str
    chart: str
    namespace: str
    version: str
    repo_url: str | None = None
    values_files: tuple[Path, ...] = ()
    set_values: tuple[str, ...] = ()
    create_namespace: bool = True
    # helm --wait: a cold runner pulls every image from scratch. A pull that is rate limited
    # fails the install at the pods' own 10 min progress deadline whatever this is set to.
    timeout: str = "10m0s"


# CI-only substitutes with no equivalent in k8s/, so they are pinned here. Components the
# repo itself pins (sealed-secrets, argo-cd, Gateway API CRDs) are read from k8s/ instead.
NGINX_GATEWAY_FABRIC = HelmChart(
    release="ngf",
    chart="oci://ghcr.io/nginx/charts/nginx-gateway-fabric",
    namespace="nginx-gateway",
    # renovate: datasource=docker depName=ghcr.io/nginx/charts/nginx-gateway-fabric
    version="2.9.2",
)
KYVERNO = HelmChart(
    release="kyverno",
    chart="kyverno",
    repo_url="https://kyverno.github.io/kyverno",
    namespace="kyverno",
    # renovate: datasource=helm depName=kyverno registryUrl=https://kyverno.github.io/kyverno
    version="3.10.0",  # Kyverno v1.20.0: the policies use the CEL MutatingPolicy API (1.20+)
)


class RepoChart(_Frozen):
    """A chart the repo itself pins: its version is read from the unit's Application, so a
    version bump in k8s/ is exercised by CI. `unit` is a directory under k8s/infra/controllers/."""

    unit: str
    release: str
    chart: str
    repo_url: str
    namespace: str
    values_file: str | None = None
    set_values: tuple[str, ...] = ()
    create_namespace: bool = True

    def at_version(self, layout: RepoLayout, version: str) -> HelmChart:
        unit_dir = layout.controller_unit(self.unit)
        return HelmChart(
            release=self.release,
            chart=self.chart,
            namespace=self.namespace,
            version=version,
            repo_url=self.repo_url,
            values_files=(unit_dir / self.values_file,) if self.values_file else (),
            set_values=self.set_values,
            create_namespace=self.create_namespace,
        )


# Named without the word "secret" on purpose: CodeQL treats any value read through such an
# identifier as sensitive data, and none of these are.
SEALING_CONTROLLER = RepoChart(
    unit="sealed-secrets",
    release="sealed-secrets",  # same release as the repo app, which then adopts it
    chart="sealed-secrets",
    repo_url="https://bitnami.github.io/sealed-secrets",
    namespace="kube-system",
    values_file="values.yaml",
    # The repo values enable a ServiceMonitor and a dashboard ConfigMap in `monitoring`; the
    # Prometheus Operator CRDs and that namespace do not exist yet at this point of the
    # bootstrap, so `helm --wait` fails on them.
    set_values=("metrics.serviceMonitor.enabled=false", "metrics.dashboards.create=false"),
    create_namespace=False,
)
SEALING_CONTROLLER_NAME = "sealed-secrets-controller"  # kubeseal --controller-name
ARGOCD = RepoChart(
    unit="argocd",
    release="argocd",
    chart="argo-cd",
    repo_url="https://argoproj.github.io/argo-helm",
    namespace=ARGOCD_NAMESPACE,
    # Minimal install; the repo's argocd Application reconciles the full config.
    set_values=("configs.params.server\\.insecure=true",),
)


class K3dRelease(_Frozen):
    """A k3d release with the SHA-256 of each supported platform's binary."""

    version: str
    sha256: dict[str, str]

    def download_url(self, platform: str) -> str:
        return f"https://github.com/k3d-io/k3d/releases/download/{self.version}/k3d-{platform}"


# Digests from the release's checksums.txt. Bump the version and all digests together
# (not tracked by Renovate on purpose: it cannot update the digests, and an unverified k3d
# must never run).
K3D_RELEASE = K3dRelease(
    version="v5.8.3",
    sha256={
        "linux-amd64": "dbaa79a76ace7f4ca230a1ff41dc7d8a5036a8ad0309e9c54f9bf3836dbe853e",
        "linux-arm64": "0b8110f2229631af7402fb828259330985918b08fefd38b7f1b788a1c8687216",
        "darwin-amd64": "fd0f8e9e8ea4d8bc3674572ca6ed0833b639bf57c43c708616d937377324cfea",
        "darwin-arm64": "8da468daa7dc7cf7cdd4735f90a9bb05179fa27858250f62e3d8cdf5b5ca0698",
    },
)


class CiRef(_Frozen):
    """An ephemeral mirror branch. Only names under ci/k3d/ validate, which confines every
    branch write and deletion to that namespace."""

    name: str

    @field_validator("name")
    @classmethod
    def _under_ci_prefix(cls, name: str) -> str:
        if not name.startswith(CI_REF_PREFIX) or name == CI_REF_PREFIX:
            raise ValueError(f"must be under {CI_REF_PREFIX}")
        return name

    @property
    def qualified(self) -> str:
        return f"refs/heads/{self.name}"

    @classmethod
    def of(cls, name: str) -> CiRef:
        try:
            return cls(name=name)
        except ValidationError as error:
            raise ConfigurationError(
                f"refusing CI ref {name!r} (must be under {CI_REF_PREFIX})"
            ) from error

    @classmethod
    def resolve(
        cls,
        explicit: str | None,
        *,
        from_env: str | None,
        github_sha: str | None,
        clock: Callable[[], float] = time.time,
    ) -> CiRef:
        """--ci-ref, else $CI_REF, else ci/k3d/<sha> in Actions, else ci/k3d/local-<epoch>."""
        if name := explicit or from_env:
            return cls.of(name)
        if github_sha:
            return cls.of(f"{CI_REF_PREFIX}{github_sha[:12]}")
        return cls.of(f"{CI_REF_PREFIX}local-{int(clock())}")


class ValidateTimings(_Frozen):
    """Timeouts (seconds) and stability window of `validate`."""

    appear_timeout: PositiveInt = 420
    health_timeout: PositiveInt = 1200
    stable_polls: PositiveInt = 2
    poll_interval: PositiveInt = 20
