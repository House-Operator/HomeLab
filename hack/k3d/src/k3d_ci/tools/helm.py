"""helm, pinned to one kube context. Charts install from `--repo` URLs or OCI references,
so the user's local Helm repository list is never modified."""

from __future__ import annotations

from k3d_ci.config import HelmChart
from k3d_ci.process import CommandRunner


class Helm:
    def __init__(self, runner: CommandRunner, kube_context: str) -> None:
        self._runner = runner
        self._kube_context = kube_context

    def upgrade_install(self, chart: HelmChart) -> None:
        args = [
            "upgrade",
            "--install",
            chart.release,
            chart.chart,
            "--version",
            chart.version,
            "--namespace",
            chart.namespace,
            "--kube-context",
            self._kube_context,
            "--wait",
            "--timeout",
            chart.timeout,
        ]
        if chart.repo_url:
            args += ["--repo", chart.repo_url]
        if chart.create_namespace:
            args.append("--create-namespace")
        for values_file in chart.values_files:
            args += ["--values", str(values_file)]
        for assignment in chart.set_values:
            args += ["--set", assignment]
        self._runner.stream("helm", *args)
