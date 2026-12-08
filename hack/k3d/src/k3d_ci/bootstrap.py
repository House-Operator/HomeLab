"""Stand up the k3d prod replica and hand off to `validate`.

1. create the k3d cluster (hack/k3d/k3d.yaml)
2. install what Argo CD expects to pre-exist on this runner:
   - the `nvme` StorageClass aliased to local-path, so every `nvme` PVC binds unchanged
   - the repo's Gateway API CRDs + nginx-gateway-fabric (substitute for Cilium's gateway)
   - the sealed-secrets controller (same chart, version and name as the repo app, which then
     adopts it) and its public certificate
   - Kyverno + the CI mutation policy (hack/k3d/policies)
   - Argo CD (the repo's `argocd` Application self-manages it afterwards)
3. build the CI mirror and publish it as a GitHub-signed commit on its ci/k3d/ branch
4. apply the AppProject and a root Application pointing at the mirror; Argo CD auto-syncs
   everything from there and `validate` only waits and gates.

Chart versions the repo pins (sealed-secrets, argo-cd) are read from k8s/, so a version bump
there is exercised here; only CI-only substitutes are pinned in `config`.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from k3d_ci.config import (
    ARGOCD_CHART,
    ARGOCD_NAMESPACE,
    ARGOCD_REPO,
    KYVERNO,
    NGINX_GATEWAY_FABRIC,
    SEALED_SECRETS_CHART,
    SEALED_SECRETS_CONTROLLER,
    SEALED_SECRETS_NAMESPACE,
    SEALED_SECRETS_REPO,
    CiRef,
    ClusterConfig,
    HelmChart,
    RepoLayout,
)
from k3d_ci.console import log, section
from k3d_ci.errors import ClusterError, ConfigurationError
from k3d_ci.kube import KubeApi
from k3d_ci.mirror.builder import MirrorBuilder, MirrorPublisher
from k3d_ci.polling import Poller
from k3d_ci.process import CommandRunner
from k3d_ci.repository import HomelabRepository
from k3d_ci.state import RunState
from k3d_ci.tools.helm import Helm
from k3d_ci.tools.k3d import K3d
from k3d_ci.tools.kubectl import Kubectl
from k3d_ci.tools.kubeseal import Kubeseal
from k3d_ci.yamlio import as_mapping, dump_documents, load_documents, set_in

REQUIRED_TOOLS = ("k3d", "kubectl", "helm", "kubeseal", "git")
DEFAULT_CLASS_ANNOTATION = "storageclass.kubernetes.io/is-default-class"
NVME_STORAGE_CLASS = {
    "apiVersion": "storage.k8s.io/v1",
    "kind": "StorageClass",
    "metadata": {"name": "nvme", "annotations": {DEFAULT_CLASS_ANNOTATION: "true"}},
    "provisioner": "rancher.io/local-path",
    "volumeBindingMode": "WaitForFirstConsumer",
    "reclaimPolicy": "Delete",
}
K3S_STORAGE_CLASS = "local-path"
KYVERNO_POLICY_CRD = "mutatingpolicies.policies.kyverno.io"
NODES_READY_SECONDS = 120
ROLLOUT_SECONDS = 180
SHORT_WAIT_SECONDS = 120


@dataclass(frozen=True)
class RepoCharts:
    """The charts whose versions come from the repo's own Applications."""

    sealed_secrets: HelmChart
    argocd: HelmChart

    @classmethod
    def read(cls, layout: RepoLayout) -> RepoCharts:
        repository = HomelabRepository(layout.root)

        def version(unit: Path, chart: str) -> str:
            app_file = unit / "application.yaml"
            found = repository.chart_version(app_file, chart)
            if not found:
                where = repository.relative(app_file)
                raise ConfigurationError(f"could not read the {chart} chart version from {where}")
            return found

        sealed_secrets = version(layout.sealed_secrets_unit, SEALED_SECRETS_CHART)
        argocd = version(layout.argocd_unit, ARGOCD_CHART)
        log.info("chart versions from repo: sealed-secrets=%s argo-cd=%s", sealed_secrets, argocd)
        return cls(
            sealed_secrets=HelmChart(
                release="sealed-secrets",
                chart=SEALED_SECRETS_CHART,
                repo_url=SEALED_SECRETS_REPO,
                namespace=SEALED_SECRETS_NAMESPACE,
                version=sealed_secrets,
                values_files=(layout.sealed_secrets_unit / "values.yaml",),
                create_namespace=False,
            ),
            argocd=HelmChart(
                release="argocd",
                chart=ARGOCD_CHART,
                repo_url=ARGOCD_REPO,
                namespace=ARGOCD_NAMESPACE,
                version=argocd,
                # Minimal install; the repo's argocd Application reconciles the full config.
                set_values=("configs.params.server\\.insecure=true",),
            ),
        )


class Bootstrapper:
    def __init__(
        self,
        *,
        runner: CommandRunner,
        layout: RepoLayout,
        cluster: ClusterConfig,
        ci_ref: CiRef,
        publisher: MirrorPublisher | None,
        poller: Poller | None = None,
    ) -> None:
        self._runner = runner
        self._layout = layout
        self._cluster = cluster
        self._ci_ref = ci_ref
        self._publisher = publisher
        self._poller = poller or Poller()
        self._k3d = K3d(runner)
        self._kubectl = Kubectl(runner, cluster.kube_context)
        self._helm = Helm(runner, cluster.kube_context)
        self._kubeseal = Kubeseal(runner, cluster.kube_context)

    def run(self) -> None:
        if self._publisher is None:
            raise ConfigurationError(
                f"bootstrap publishes the mirror as a PUBLIC branch ({self._ci_ref.name}) for "
                "Argo CD to clone: re-run with --push (CI publishes automatically) and a "
                "GITHUB_TOKEN with contents:write (locally: GITHUB_TOKEN=$(gh auth token))"
            )
        self._runner.require(*REQUIRED_TOOLS)
        charts = RepoCharts.read(self._layout)
        self._create_cluster()
        with KubeApi.connect(self._cluster.kube_context) as api:
            self._require(api.nodes_ready, "all nodes Ready", NODES_READY_SECONDS)
            self._install_storage_class(api)
            self._install_gateway(api)
            cert_pem = self._install_sealed_secrets(charts.sealed_secrets)
            self._install_kyverno(api)
            self._install_argocd(api, charts.argocd)
            self._publish_mirror(cert_pem)
            self._apply_root()
            self._prefer(
                lambda: api.deployment_available(
                    ARGOCD_NAMESPACE, "argocd-applicationset-controller"
                ),
                "argocd-applicationset-controller available",
                SHORT_WAIT_SECONDS,
            )
        RunState(ci_ref=self._ci_ref.name).save(self._layout.state_file)
        log.info("bootstrap complete — run `k3d-ci validate`")

    def _create_cluster(self) -> None:
        with section("create k3d cluster"):
            self._k3d.delete_cluster(self._cluster)  # a leftover from an earlier run
            self._k3d.create_cluster(self._cluster)

    def _install_storage_class(self, api: KubeApi) -> None:
        with section("nvme StorageClass -> local-path (default)"):
            self._kubectl.apply_manifest(json.dumps(NVME_STORAGE_CLASS))
            # k3s's bundled local-path class must not also claim to be the default.
            self._prefer(
                lambda: api.storage_class_exists(K3S_STORAGE_CLASS),
                f"{K3S_STORAGE_CLASS} StorageClass present",
                SHORT_WAIT_SECONDS,
            )
            api.remove_storage_class_annotation(K3S_STORAGE_CLASS, DEFAULT_CLASS_ANNOTATION)

    def _install_gateway(self, api: KubeApi) -> None:
        with section("Gateway API CRDs (repo-vendored) + nginx-gateway-fabric"):
            # The whole vendored directory, so a bundle version bump needs no edit here.
            self._kubectl.apply_path(self._layout.gateway_api_crds, server_side=True)
            # Replaces Cilium's gateway controller; the mirror swaps gatewayClassName to match.
            self._helm.upgrade_install(NGINX_GATEWAY_FABRIC)
            self._prefer(
                lambda: api.deployments_rolled_out(
                    NGINX_GATEWAY_FABRIC.namespace,
                    f"app.kubernetes.io/instance={NGINX_GATEWAY_FABRIC.release}",
                ),
                "nginx-gateway-fabric rolled out",
                ROLLOUT_SECONDS,
            )

    def _install_sealed_secrets(self, chart: HelmChart) -> str:
        with section("sealed-secrets controller (adopt-compatible with the repo app)"):
            self._helm.upgrade_install(chart)
            cert_pem = self._kubeseal.fetch_cert(SEALED_SECRETS_CONTROLLER, chart.namespace)
            log.info("fetched the sealed-secrets controller certificate")
            return cert_pem

    def _install_kyverno(self, api: KubeApi) -> None:
        with section("Kyverno + CI mutation policies"):
            self._helm.upgrade_install(KYVERNO)
            self._prefer(
                lambda: api.crd_established(KYVERNO_POLICY_CRD),
                f"{KYVERNO_POLICY_CRD} established",
                SHORT_WAIT_SECONDS,
            )
            self._kubectl.apply_path(self._layout.policies_dir)

    def _install_argocd(self, api: KubeApi, chart: HelmChart) -> None:
        with section("Argo CD (bootstrap; later self-managed by the argocd app)"):
            self._helm.upgrade_install(chart)
            self._require(
                lambda: api.deployment_rolled_out(ARGOCD_NAMESPACE, "argocd-repo-server"),
                "argocd-repo-server rolled out",
                ROLLOUT_SECONDS,
            )

    def _publish_mirror(self, cert_pem: str) -> None:
        with (
            section(f"build + publish the CI mirror branch ({self._ci_ref.name})"),
            tempfile.TemporaryDirectory(prefix="k3d-ci-") as scratch,
        ):
            cert = Path(scratch) / "sealed-secrets.pem"
            cert.write_text(cert_pem, encoding="utf-8")
            MirrorBuilder(
                runner=self._runner,
                repo_root=self._layout.root,
                sealer=self._kubeseal,
                cert=cert,
                ci_ref=self._ci_ref,
                publisher=self._publisher,
            ).build()

    def _apply_root(self) -> None:
        with section("apply AppProject + root (pointing at the mirror)"):
            self._kubectl.apply_path(self._layout.project)
            # Keep root's canonical repoURL (public HomeLab.git, cloneable without credentials)
            # and its automated sync; only retarget it to the mirror branch.
            documents = load_documents(self._layout.root_app)
            root = as_mapping(documents[0]) if len(documents) == 1 else None
            if root is None:
                raise ConfigurationError(f"{self._layout.root_app}: expected one Application")
            set_in(root, ("spec", "source", "targetRevision"), self._ci_ref.name)
            self._kubectl.apply_manifest(dump_documents([root]))

    def _require(self, condition: Callable[[], bool], description: str, timeout: int) -> None:
        if not self._poller.until(condition, timeout=timeout):
            raise ClusterError(f"timed out after {timeout}s waiting for: {description}")

    def _prefer(self, condition: Callable[[], bool], description: str, timeout: int) -> None:
        if not self._poller.until(condition, timeout=timeout):
            log.warning("continuing without: %s (not reached within %ss)", description, timeout)
