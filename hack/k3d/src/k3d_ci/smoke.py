"""Advisory HTTP smoke tests: reach a few UIs/APIs through `kubectl port-forward`.

They warn but never fail the gate; the result table shows what was reachable.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from k3d_ci.config import ARGOCD_NAMESPACE
from k3d_ci.console import log
from k3d_ci.errors import K3dCiError
from k3d_ci.net import http_get_status, is_success

REQUEST_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class SmokeCheck:
    name: str
    namespace: str
    service: str
    port: int
    path: str


@dataclass(frozen=True)
class SmokeResult:
    check: SmokeCheck
    status: int | None

    @property
    def passed(self) -> bool:
        return is_success(self.status)


DEFAULT_SMOKE_CHECKS = (
    SmokeCheck("argocd", ARGOCD_NAMESPACE, "argocd-server", 80, "/healthz"),
    SmokeCheck("grafana", "monitoring", "kube-prometheus-stack-grafana", 80, "/api/health"),
    SmokeCheck("vault", "vault", "vault", 8200, "/v1/sys/health"),
    # authentik (k8s/apps/auth/authentik): the SSO for everything; its Service is <release>-server.
    SmokeCheck("authentik", "authentik", "authentik-server", 80, "/-/health/ready/"),
    # Home Assistant (+ its code-server sidecar) in namespace haos; ESPHome and MQTT Explorer each have their own
    # namespace (local charts under k8s/apps/home/).
    SmokeCheck("home-assistant", "haos", "home-assistant", 8123, "/manifest.json"),
    SmokeCheck("code-server", "haos", "home-assistant-code", 8443, "/healthz"),
    SmokeCheck("esphome", "esphome", "esphome", 6052, "/"),
    SmokeCheck("mqtt-explorer", "mqtt-explorer", "mqtt-explorer", 4000, "/"),
)


class PortForwarder(Protocol):
    @abstractmethod
    def port_forward(
        self, namespace: str, service: str, remote_port: int
    ) -> AbstractContextManager[int]:
        """Forward a free loopback port to the Service while open; yields that port."""


class SmokeTester:
    def __init__(
        self,
        forwarder: PortForwarder,
        checks: Sequence[SmokeCheck] = DEFAULT_SMOKE_CHECKS,
        *,
        request_timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self._forwarder = forwarder
        self._checks = tuple(checks)
        self._request_timeout = request_timeout

    def run_all(self) -> tuple[SmokeResult, ...]:
        return tuple(self.run(check) for check in self._checks)

    def run(self, check: SmokeCheck) -> SmokeResult:
        status: int | None = None
        try:
            with self._forwarder.port_forward(check.namespace, check.service, check.port) as port:
                status = http_get_status(port, check.path, timeout=self._request_timeout)
        except K3dCiError as error:
            log.debug("smoke test %s: %s", check.name, error)
        result = SmokeResult(check, status)
        if result.passed:
            log.info("  OK   %s (HTTP %s)", check.name, status)
        else:
            log.warning("smoke test %s unreachable (advisory)", check.name)
        return result
