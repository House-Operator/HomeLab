"""Route a `/rebase` comment on a pull request to the workflow that does the work.

Runs on a GitHub-hosted runner (the self-hosted runner refuses every PR comment, see
scripts/runner-job-started-hook.sh) with the workflow token only: it dispatches a workflow and
comments, nothing else. The workflow itself has already checked that the commenter is the owner.

  owner's PR into main    -> update-branch.yaml (merges main in, safe conflict rules only)
  Renovate's PR           -> renovate.yaml      (Renovate rebases its own branch; this also works
                             when the PR conflicts, where GitHub runs no pull_request workflow
                             and so ticking Renovate's box can do nothing)
  anything else           -> a comment saying why nothing happened

Inputs (environment): GH_TOKEN, GH_REPO, PR, GITHUB_SERVER_URL, GITHUB_RUN_ID.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field

from github import (
    Environment,
    GitHubClient,
    GitHubError,
    PullRequest,
    UrllibTransport,
    pull_request_number,
)
from report import Sanitizer, WorkflowOutput

OWNER_ID = 20031065  # ogizhelev
RENOVATE_ID = 364831651  # houseoperatorapp[bot]
REF = "main"
RENOVATE_BRANCH_PREFIX = "renovate/"


@dataclass(frozen=True)
class Route:
    """What to do for one PR: a dispatch (workflow + inputs) or only a reply."""

    reply: str
    workflow: str = ""
    inputs: Mapping[str, str] = field(default_factory=dict[str, str])


class RebaseRouter:
    """The policy, free of I/O."""

    def __init__(self, repository: str, base: str = REF) -> None:
        self._repository = repository
        self._base = base

    def route(self, pr: PullRequest) -> Route:
        if not (
            pr.state == "open" and pr.head_repo == self._repository and pr.base_ref == self._base
        ):
            return Route(f"Not an open, same-repo PR into `{self._base}`: nothing to do.")
        if pr.author_id == OWNER_ID:
            return Route(
                "Updating the branch with `main` (safe conflict rules only); "
                "the result is posted here.",
                workflow="update-branch.yaml",
                inputs={"pr": str(pr.number)},
            )
        if pr.author_id == RENOVATE_ID and pr.head_ref.startswith(RENOVATE_BRANCH_PREFIX):
            return Route(
                "Started Renovate: it rebases its own PR (conflicts too) within a few minutes.",
                workflow="renovate.yaml",
            )
        return Route("Only the owner's and Renovate's PRs can be rebased here.")


def main(env: Mapping[str, str] | None = None, client: GitHubClient | None = None) -> int:
    environment = Environment(os.environ if env is None else env)
    sanitizer = Sanitizer()
    output = WorkflowOutput(sanitizer)
    try:
        repository = environment.require("GH_REPO")
        if client is None:
            token = environment.require("GH_TOKEN")
            sanitizer.register(token)
            client = GitHubClient(UrllibTransport(token), repository)
        number = pull_request_number(environment.require("PR"))
        route = RebaseRouter(repository).route(client.pull_request(number))
        if route.workflow:
            client.dispatch(route.workflow, REF, route.inputs)
        client.comment(number, f"**/rebase**: {route.reply}")
    except GitHubError as error:
        output.error(str(error))
        return 1
    output.notice(f"PR #{number}: {route.reply}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
