"""Remove what a run created: the k3d cluster and the mirror branch.

Best effort, so it is safe in an `if: always()` step. The branch is deleted through the
GitHub API and only ever as a `CiRef`, which confines deletion to ci/k3d/.
"""

from __future__ import annotations

from k3d_ci.config import CiRef, ClusterConfig, RepoLayout
from k3d_ci.console import log, section
from k3d_ci.errors import K3dCiError
from k3d_ci.github import GitHubClient
from k3d_ci.process import CommandRunner
from k3d_ci.state import RunState
from k3d_ci.tools.k3d import K3d


class Teardown:
    def __init__(
        self,
        *,
        runner: CommandRunner,
        layout: RepoLayout,
        cluster: ClusterConfig,
        ci_ref: CiRef | None,
        github: GitHubClient | None,
    ) -> None:
        self._runner = runner
        self._layout = layout
        self._cluster = cluster
        self._ci_ref = ci_ref
        self._github = github

    def run(self) -> None:
        with section("tear down"):
            self._delete_cluster()
            self._delete_mirror_branch()
            RunState.clear(self._layout.state_file)

    def _delete_cluster(self) -> None:
        try:
            deleted = K3d(self._runner).delete_cluster(self._cluster)
        except K3dCiError as error:
            log.warning("could not delete the k3d cluster: %s", error)
            return
        if deleted:
            log.info("deleted k3d cluster %s", self._cluster.name)
        else:
            log.warning("could not delete k3d cluster %s (already gone?)", self._cluster.name)

    def _delete_mirror_branch(self) -> None:
        if self._ci_ref is None:
            log.warning("no CI ref known (--ci-ref, CI_REF or a local run state); branch kept")
            return
        if self._github is None:
            log.warning(
                "mirror branch %s kept (--keep-branch, or no GitHub token)", self._ci_ref.name
            )
            return
        try:
            deleted = self._github.delete_branch(self._ci_ref)
        except K3dCiError as error:
            log.warning("could not delete mirror branch %s: %s", self._ci_ref.name, error)
            return
        if deleted:
            log.info("deleted mirror branch %s", self._ci_ref.name)
        else:
            log.info("mirror branch %s was already gone", self._ci_ref.name)
