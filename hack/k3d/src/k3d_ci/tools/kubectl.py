"""kubectl, pinned to one kube context. Used where the API client has no equivalent:
applying manifest files and directories, port-forwarding, and cluster-info dumps."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from k3d_ci.console import log
from k3d_ci.net import free_local_port, wait_until_listening
from k3d_ci.process import CommandResult, CommandRunner

PORT_FORWARD_READY_SECONDS = 5.0


class Kubectl:
    def __init__(self, runner: CommandRunner, kube_context: str) -> None:
        self._runner = runner
        self._kube_context = kube_context

    def apply_path(self, path: Path, *, server_side: bool = False) -> None:
        """Apply a manifest file or every manifest in a directory."""
        args = ["apply", "--filename", str(path)]
        if server_side:
            args.append("--server-side")
        self._runner.stream("kubectl", "--context", self._kube_context, *args)

    def apply_manifest(self, manifest: str) -> None:
        """Apply a manifest (YAML or JSON) passed on stdin."""
        result = self._kubectl("apply", "--filename", "-", input_text=manifest)
        for line in result.stdout.splitlines():
            log.info("  %s", line)

    @contextmanager
    def port_forward(self, namespace: str, service: str, remote_port: int) -> Generator[int]:
        """Forward a free loopback port to a Service; yields the local port."""
        local_port = free_local_port()
        with self._runner.background(
            "kubectl",
            "--context",
            self._kube_context,
            "--namespace",
            namespace,
            "port-forward",
            f"service/{service}",
            f"{local_port}:{remote_port}",
            "--address",
            "127.0.0.1",
        ):
            wait_until_listening(local_port, timeout=PORT_FORWARD_READY_SECONDS)
            yield local_port

    def dump_cluster_info(self, output_dir: Path) -> bool:
        return self._kubectl(
            "cluster-info",
            "dump",
            "--all-namespaces",
            "--output-directory",
            str(output_dir),
            check=False,
        ).ok

    def _kubectl(
        self, *args: str, input_text: str | None = None, check: bool = True
    ) -> CommandResult:
        return self._runner.run(
            "kubectl", "--context", self._kube_context, *args, input_text=input_text, check=check
        )
