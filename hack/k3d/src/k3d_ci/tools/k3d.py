"""k3d cluster lifecycle."""

from __future__ import annotations

from k3d_ci.config import ClusterConfig
from k3d_ci.process import CommandRunner


class K3d:
    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def create_cluster(self, cluster: ClusterConfig) -> None:
        # The kubeconfig gains the cluster's context, but the user's current context is left
        # alone: every call in this tool names the k3d context explicitly.
        self._runner.stream(
            "k3d",
            "cluster",
            "create",
            "--config",
            str(cluster.config_file),
            "--kubeconfig-switch-context=false",
        )

    def delete_cluster(self, cluster: ClusterConfig) -> bool:
        return self._runner.run("k3d", "cluster", "delete", cluster.name, check=False).ok
