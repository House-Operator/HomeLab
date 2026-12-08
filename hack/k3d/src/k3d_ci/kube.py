"""Typed access to the k3d cluster through the official Kubernetes Python client.

Reads and simple patches use the API; manifest files are applied with kubectl
(`tools.kubectl`). Every API failure surfaces as `ClusterError` with status and reason only;
response bodies are never echoed.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from typing import Protocol

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import HTTPError

from k3d_ci.errors import ClusterError
from k3d_ci.yamlio import YamlMapping, as_list, as_mapping, get_in

NOT_FOUND = 404
ARGOCD_GROUP = "argoproj.io"
ARGOCD_VERSION = "v1alpha1"
APPLICATIONS = "applications"


class _Condition(Protocol):
    @property
    @abstractmethod
    def type(self) -> str | None:
        """The condition type, e.g. `Ready`."""

    @property
    @abstractmethod
    def status(self) -> str | None:
        """`True`, `False` or `Unknown`."""


def condition_true(conditions: Sequence[_Condition] | None, condition_type: str) -> bool:
    return any(c.type == condition_type and c.status == "True" for c in conditions or ())


def is_rolled_out(deployment: client.V1Deployment) -> bool:
    """`kubectl rollout status` semantics: the newest generation is observed, every replica is
    updated and available, and no old replica is left."""
    status, spec = deployment.status, deployment.spec
    if status is None:
        return False
    generation = deployment.metadata.generation if deployment.metadata else None
    if (status.observed_generation or 0) < (generation or 0):
        return False
    updated = status.updated_replicas or 0
    if spec.replicas is not None and updated < spec.replicas:
        return False
    if (status.replicas or 0) > updated:
        return False
    return (status.available_replicas or 0) >= updated


class KubeApi:
    def __init__(self, api_client: client.ApiClient) -> None:
        self._core = client.CoreV1Api(api_client)
        self._apps = client.AppsV1Api(api_client)
        self._extensions = client.ApiextensionsV1Api(api_client)
        self._storage = client.StorageV1Api(api_client)
        self._custom = client.CustomObjectsApi(api_client)

    @staticmethod
    @contextmanager
    def connect(kube_context: str) -> Generator[KubeApi]:
        """An API session bound to `kube_context` (never the kubeconfig's current context)."""
        try:
            # kubernetes.config's loaders carry no parameter annotations.
            api_client = config.new_client_from_config(  # pyright: ignore[reportUnknownMemberType]
                context=kube_context, persist_config=False
            )
        except (config.ConfigException, OSError) as error:
            raise ClusterError(
                f"cannot use kubeconfig context {kube_context!r}: {error}"
            ) from error
        with api_client:
            yield KubeApi(api_client)

    def nodes_ready(self) -> bool:
        nodes = _call(lambda: self._core.list_node().items)
        return bool(nodes) and all(
            node.status is not None and condition_true(node.status.conditions, "Ready")
            for node in nodes
        )

    def crd_established(self, name: str) -> bool:
        crd = _read(lambda: self._extensions.read_custom_resource_definition(name))
        return (
            crd is not None
            and crd.status is not None
            and condition_true(crd.status.conditions, "Established")
        )

    def deployment_available(self, namespace: str, name: str) -> bool:
        deployment = _read(lambda: self._apps.read_namespaced_deployment(name, namespace))
        return (
            deployment is not None
            and deployment.status is not None
            and condition_true(deployment.status.conditions, "Available")
        )

    def deployment_rolled_out(self, namespace: str, name: str) -> bool:
        deployment = _read(lambda: self._apps.read_namespaced_deployment(name, namespace))
        return deployment is not None and is_rolled_out(deployment)

    def deployments_rolled_out(self, namespace: str, label_selector: str) -> bool:
        deployments = _call(
            lambda: (
                self._apps.list_namespaced_deployment(
                    namespace, label_selector=label_selector
                ).items
            )
        )
        return bool(deployments) and all(map(is_rolled_out, deployments))

    def storage_class_exists(self, name: str) -> bool:
        return _read(lambda: self._storage.read_storage_class(name)) is not None

    def remove_storage_class_annotation(self, name: str, key: str) -> bool:
        """Merge-patch the annotation away; False if the StorageClass does not exist."""
        patch = {"metadata": {"annotations": {key: None}}}
        return _read(lambda: self._storage.patch_storage_class(name, patch)) is not None

    def list_applications(self, namespace: str) -> list[YamlMapping]:
        response = _call(
            lambda: self._custom.list_namespaced_custom_object(
                ARGOCD_GROUP, ARGOCD_VERSION, namespace, APPLICATIONS
            )
        )
        items = as_list(get_in(response, "items")) or []
        return [mapping for item in items if (mapping := as_mapping(item)) is not None]

    def pods(self) -> list[client.V1Pod]:
        return _call(lambda: self._core.list_pod_for_all_namespaces().items)

    def events(self) -> list[client.CoreV1Event]:
        return _call(lambda: self._core.list_event_for_all_namespaces().items)


def http_status(error: ApiException) -> int | None:
    # ApiException sets its attributes from unannotated parameters; read them untyped.
    status = vars(error).get("status")
    return status if isinstance(status, int) else None


def _call[T](request: Callable[[], T]) -> T:
    try:
        return request()
    except ApiException as error:
        raise ClusterError(
            f"Kubernetes API error: {http_status(error)} {vars(error).get('reason')}"
        ) from error
    except (HTTPError, OSError) as error:
        raise ClusterError(f"Kubernetes API unreachable: {type(error).__name__}") from error


def _read[T](request: Callable[[], T]) -> T | None:
    """Like `_call`, but a missing object (404) is None rather than an error."""
    try:
        return _call(request)
    except ClusterError as error:
        cause = error.__cause__
        if isinstance(cause, ApiException) and http_status(cause) == NOT_FOUND:
            return None
        raise
