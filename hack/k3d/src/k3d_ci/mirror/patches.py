"""Git-content patches that make the mirror syncable on a GPU-less, Proxmox-less, offline
runner. Only what Argo CD reads from git lives here; stubbing unpullable images is done by
Kyverno at admission (hack/k3d/policies/), because pattern-based mutation also covers apps
added later.

Each patch is small, declarative and tolerant of a missing target file, so the list in
`default_patches` can grow without touching the builder.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import SecretStr

from k3d_ci.argocd import APPLICATION_KIND, SKIP, Application
from k3d_ci.config import HOMELAB_REPO_SUFFIX, CiRef, RepoLayout
from k3d_ci.console import log
from k3d_ci.repository import HomelabRepository
from k3d_ci.textscan import iter_files, read_text_lenient, sets_field
from k3d_ci.yamlio import (
    YAMLError,
    YamlMapping,
    as_list,
    as_mapping,
    delete_in,
    is_kind,
    load_documents,
    set_in,
    write_documents,
)

GPU_PRESENT_LABEL = "nvidia.com/gpu.present"
# Root token of the CI-only dev-mode Vault: a mock, but still never shown in a log.
VAULT_DEV_ROOT_TOKEN = SecretStr("ci-root")

KeyPath = tuple[str, ...]


class MirrorPatch(Protocol):
    @abstractmethod
    def apply(self, tree: Path) -> None:
        """Patch the mirror work tree in place."""


def edit_documents(
    path: Path, edit: Callable[[YamlMapping], bool], *, best_effort: bool = False
) -> bool:
    """Run `edit` on every mapping document of a YAML file; rewrite the file only if one
    changed. With `best_effort`, an unparsable file (e.g. a Helm template) is skipped."""
    try:
        documents = load_documents(path)
    except YAMLError:
        if not best_effort:
            raise
        log.debug("not YAML, left as is: %s", path)
        return False
    changed = False
    for document in documents:
        mapping = as_mapping(document)
        if mapping is not None:
            changed = edit(mapping) or changed
    if changed:
        write_documents(path, documents)
    return changed


def _revealed(value: object) -> object:
    """The plain value to write into a file (secrets are unwrapped only here)."""
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def _source_nodes(application: YamlMapping) -> list[YamlMapping]:
    """The editable spec.source and spec.sources[] mappings of an Application document."""
    spec = as_mapping(application.get("spec")) or {}
    nodes = [spec.get("source"), *(as_list(spec.get("sources")) or [])]
    return [mapping for node in nodes if (mapping := as_mapping(node)) is not None]


def _single_application(path: Path) -> YamlMapping | None:
    """The Application of a single-document Application file; None for anything else, so
    other kinds (e.g. the AppProject) never get fields materialized into them."""
    try:
        documents = load_documents(path)
    except YAMLError:
        return None
    if len(documents) != 1 or not is_kind(documents[0], APPLICATION_KIND):
        return None
    return as_mapping(documents[0])


@dataclass(frozen=True)
class RetargetHomelabSources:
    """Point every HomeLab.git source (app sources and multi-source `$values` refs) at the
    mirror branch, so Argo CD syncs the patched content and keeps auto-syncing it."""

    ci_ref: CiRef

    def apply(self, tree: Path) -> None:
        files = [RepoLayout(tree).root_app, *HomelabRepository(tree).app_files()]
        retargeted = sum(self._retarget(path) for path in files if path.is_file())
        log.info("patch: %d Application file(s) -> %s", retargeted, self.ci_ref.name)

    def _retarget(self, path: Path) -> bool:
        application = _single_application(path)
        if application is None:
            return False
        sources = [
            source
            for source in _source_nodes(application)
            if str(source.get("repoURL", "")).endswith(HOMELAB_REPO_SUFFIX)
        ]
        for source in sources:
            source["targetRevision"] = self.ci_ref.name
        if sources:
            write_documents(path, [application])
        return bool(sources)


@dataclass(frozen=True)
class SetValues:
    """Set values (creating parent mappings) in every document of one YAML file."""

    path: str
    assignments: tuple[tuple[KeyPath, object], ...]
    description: str

    def apply(self, tree: Path) -> None:
        target = tree / self.path
        if target.is_file() and edit_documents(target, self._assign):
            log.info("patch: %s", self.description)

    def _assign(self, document: YamlMapping) -> bool:
        for keys, value in self.assignments:
            set_in(document, keys, _revealed(value))
        return bool(self.assignments)


@dataclass(frozen=True)
class DeleteKeys:
    """Delete keys from every document of one YAML file (best effort)."""

    path: str
    key_paths: tuple[KeyPath, ...]
    description: str

    def apply(self, tree: Path) -> None:
        target = tree / self.path
        if target.is_file() and edit_documents(target, self._delete, best_effort=True):
            log.info("patch: %s", self.description)

    def _delete(self, document: YamlMapping) -> bool:
        removed = [delete_in(document, *keys) for keys in self.key_paths]
        return any(removed)


@dataclass(frozen=True)
class RemoveFile:
    """Remove a file from the mirror (a documented CI-only exemption)."""

    path: str
    description: str

    def apply(self, tree: Path) -> None:
        target = tree / self.path
        if target.is_file():
            target.unlink()
            log.info("patch: %s", self.description)


@dataclass(frozen=True)
class RetargetBackend:
    """Point an HTTPRoute's backendRefs from one Service to another in one file. For Services
    the simulated stack lacks (e.g. HA-only `vault-active`): a route to a missing Service is
    reported Degraded by Argo CD."""

    path: str
    old: str
    new: str
    description: str

    def apply(self, tree: Path) -> None:
        target = tree / self.path
        if target.is_file() and edit_documents(target, self._retarget):
            log.info("patch: %s", self.description)

    def _retarget(self, document: YamlMapping) -> bool:
        spec = as_mapping(document.get("spec")) or {}
        changed = False
        for rule in as_list(spec.get("rules")) or []:
            for ref in as_list((as_mapping(rule) or {}).get("backendRefs")) or []:
                backend = as_mapping(ref)
                if backend is not None and backend.get("name") == self.old:
                    backend["name"] = self.new
                    changed = True
        return changed


@dataclass(frozen=True)
class ReplaceGatewayClass:
    """Swap Cilium's GatewayClass for nginx-gateway-fabric's (installed by bootstrap)."""

    old: str = "cilium"
    new: str = "nginx"

    def apply(self, tree: Path) -> None:
        candidates = [
            path
            for path in iter_files(tree / "k8s")
            if sets_field(read_text_lenient(path), "gatewayClassName", self.old)
        ]
        changed = [
            path for path in candidates if edit_documents(path, self._swap, best_effort=True)
        ]
        log.info("patch: gatewayClassName %s -> %s in %d file(s)", self.old, self.new, len(changed))

    def _swap(self, document: YamlMapping) -> bool:
        spec = as_mapping(document.get("spec"))
        if spec is None or spec.get("gatewayClassName") != self.old:
            return False
        spec["gatewayClassName"] = self.new
        return True


@dataclass(frozen=True)
class RemoveSkippedApplications:
    """Drop Applications annotated `k3d-validate.homelab/expect: skip` (e.g. Cilium, which
    would break k3d's flannel networking). `degraded` apps stay synced but are not gated;
    the annotation lives on the Application, so a new un-simulatable app needs one line."""

    def apply(self, tree: Path) -> None:
        repository = HomelabRepository(tree)
        for path in repository.app_files():
            document = _single_application(path)
            application = Application.parse(document) if document is not None else None
            if application is not None and application.expectation == SKIP:
                path.unlink()
                log.info("patch: skip (removed from mirror): %s", repository.relative(path))


def default_patches(ci_ref: CiRef) -> tuple[MirrorPatch, ...]:
    """The mirror's patches, applied in order."""
    return (
        RetargetHomelabSources(ci_ref),
        SetValues(
            "k8s/apps/security/vault/values.yaml",
            (
                (("server", "dev", "enabled"), True),
                (("server", "dev", "devRootToken"), VAULT_DEV_ROOT_TOKEN),
                (("server", "ha", "enabled"), False),
                (("server", "standalone", "enabled"), False),
            ),
            "vault -> dev mode (auto-unsealed, in-memory; no prod unseal keys needed)",
        ),
        # Documented exemption: this PostSync hook configures the prod HA Vault's real
        # GitHub/GitHub-Actions/authentik OIDC auth, waits on the HA-only `vault-active` Service and
        # authenticates with the prod root token, so it would sit Running forever here.
        RemoveFile(
            "k8s/apps/security/vault/manifests/configure-auth.yaml",
            "vault PostSync hook removed (prod-only)",
        ),
        # vault.lan splits the raft-snapshot path to the HA-only `vault-active` Service; the
        # dev-mode Vault has no such Service, so route everything to `vault-ui`.
        RetargetBackend(
            "k8s/apps/security/vault/manifests/httproute.yaml",
            "vault-active",
            "vault-ui",
            "vault HTTPRoute: vault-active -> vault-ui (no HA Service in dev mode)",
        ),
        # Prod runs authentik as 2 server + 2 worker replicas on a 2-instance database; one k3d
        # node (and the runner's memory) wants one of each.
        SetValues(
            "k8s/apps/auth/authentik/values.yaml",
            ((("server", "replicas"), 1), (("worker", "replicas"), 1)),
            "authentik -> 1 server + 1 worker",
        ),
        SetValues(
            "k8s/apps/auth/authentik/manifests-db/cluster.yaml",
            ((("spec", "instances"), 1),),
            "authentik-db -> 1 instance",
        ),
        # The ServiceMonitor CRD and the `monitoring` namespace (the dashboard ConfigMap's
        # target) only appear with kube-prometheus-stack, a later sync wave than sealed-secrets.
        SetValues(
            "k8s/infra/controllers/sealed-secrets/values.yaml",
            (
                (("metrics", "serviceMonitor", "enabled"), False),
                (("metrics", "dashboards", "create"), False),
            ),
            "sealed-secrets: ServiceMonitor + dashboard off (their CRD/namespace come later)",
        ),
        # The `nvidia` RuntimeClass is deliberately not patched: k3s ships an identical one and
        # its `handler` is immutable. Frigate is expect: degraded (Helm-templated, needs cameras).
        DeleteKeys(
            "k8s/infra/monitoring/nvidia-gpu-exporter/manifests/daemonset.yaml",
            (("spec", "template", "spec", "nodeSelector", GPU_PRESENT_LABEL),),
            "nvidia-gpu-exporter: GPU nodeSelector stripped",
        ),
        DeleteKeys(
            "k8s/infra/gpu/nvidia-device-plugin/values.yaml",
            (("nodeSelector", GPU_PRESENT_LABEL), ("runtimeClassName",)),
            "nvidia-device-plugin: GPU nodeSelector and runtimeClassName stripped",
        ),
        ReplaceGatewayClass(),
        RemoveSkippedApplications(),
    )
