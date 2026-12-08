"""What to look at when something failed.

`print_failure_diagnostics` runs after a failed `validate`; `DiagnosticsCollector` writes the
same views (plus a `kubectl cluster-info dump`) to files that CI uploads as an artifact.
Cluster content is printed as untrusted text, and collection is best effort: it never fails.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from k3d_ci.argocd import LiveApplication
from k3d_ci.config import ARGOCD_NAMESPACE
from k3d_ci.console import log, section, untrusted_output
from k3d_ci.errors import K3dCiError
from k3d_ci.kube import KubeApi
from k3d_ci.report import applications_table, events_table, pods_table
from k3d_ci.tools.kubectl import Kubectl
from k3d_ci.validate import ValidationReport

EVENT_TAIL = 50


def live_applications(api: KubeApi) -> list[LiveApplication]:
    applications = (LiveApplication.of(r) for r in api.list_applications(ARGOCD_NAMESPACE))
    return [app for app in applications if app is not None]


def print_failure_diagnostics(api: KubeApi, report: ValidationReport) -> None:
    now = datetime.now(UTC)
    with section("DIAGNOSTICS (validation failed)"), untrusted_output():
        _print("Applications", lambda: applications_table(live_applications(api)))
        _print(
            "pods not Running/Completed",
            lambda: pods_table(api.pods(), unhealthy_only=True, now=now),
        )
        _print(
            f"last {EVENT_TAIL} events",
            lambda: events_table(api.events(), now=now, limit=EVENT_TAIL),
        )
        failing = {name for name, status in report.gated.items() if not status.passes}
        try:
            applications = live_applications(api)
        except K3dCiError as error:
            log.warning("could not read Application conditions: %s", error)
            return
        for app in applications:
            if app.name in failing:
                log.info("--- %s [%s] ---", app.name, report.gated[app.name])
                for message in app.messages:
                    log.info("%s", message)


def _print(title: str, render: Callable[[], str]) -> None:
    try:
        log.info("--- %s ---\n%s", title, render())
    except K3dCiError as error:
        log.warning("could not read %s: %s", title, error)


class DiagnosticsCollector:
    def __init__(self, *, kube_context: str, kubectl: Kubectl) -> None:
        self._kube_context = kube_context
        self._kubectl = kubectl

    def collect(self, output_dir: Path) -> None:
        output_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC)
        try:
            with KubeApi.connect(self._kube_context) as api:
                self._write(
                    output_dir / "apps.txt", lambda: applications_table(live_applications(api))
                )
                self._write(
                    output_dir / "pods.txt",
                    lambda: pods_table(api.pods(), unhealthy_only=False, now=now),
                )
                self._write(output_dir / "events.txt", lambda: events_table(api.events(), now=now))
        except K3dCiError as error:
            log.warning("no API diagnostics (cluster unreachable?): %s", error)
        try:
            if not self._kubectl.dump_cluster_info(output_dir / "dump"):
                log.warning("kubectl cluster-info dump failed")
        except K3dCiError as error:
            log.warning("no cluster-info dump: %s", error)
        log.info("diagnostics written to %s", output_dir)

    @staticmethod
    def _write(path: Path, render: Callable[[], str]) -> None:
        try:
            path.write_text(render() + "\n", encoding="utf-8")
        except K3dCiError as error:
            log.warning("could not collect %s: %s", path.name, error)
