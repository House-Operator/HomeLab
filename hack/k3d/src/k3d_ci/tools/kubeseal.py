"""kubeseal: fetch the CI controller's public certificate and seal mock Secrets with it."""

from __future__ import annotations

from pathlib import Path

from k3d_ci.process import CommandRunner


class Kubeseal:
    def __init__(self, runner: CommandRunner, kube_context: str | None = None) -> None:
        self._runner = runner
        self._kube_context = kube_context

    def fetch_cert(self, controller_name: str, controller_namespace: str) -> str:
        """The controller's public certificate (PEM); not a secret."""
        context = ["--context", self._kube_context] if self._kube_context else []
        return self._runner.run(
            "kubeseal",
            *context,
            "--controller-name",
            controller_name,
            "--controller-namespace",
            controller_namespace,
            "--fetch-cert",
        ).stdout

    def seal(self, secret_manifest: str, cert: Path) -> str:
        """Seal a Secret manifest (passed on stdin, never written to disk) to `cert`.
        Strict scope: it only unseals under the same name and namespace."""
        return self._runner.run(
            "kubeseal",
            "--cert",
            str(cert),
            "--format",
            "yaml",
            "--scope",
            "strict",
            input_text=secret_manifest,
        ).stdout
