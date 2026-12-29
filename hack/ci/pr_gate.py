"""May this pull request be updated by update-branch.yaml? Decided BEFORE Vault is touched.

Reads the PR with the read-only GITHUB_TOKEN and answers through $GITHUB_OUTPUT: `go`, and when
go is true `head` and `ref`; when false a `note` that the report step posts. The branch name that
leaves here has been validated, so later steps may put it in argv and refspecs.

Inputs (environment): GH_TOKEN, GH_REPO, PR.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from gitcli import is_branch_name, is_commit_id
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
DEPENDABOT_ID = 49699333  # dependabot[bot]: no merge path of its own; the owner merges its PRs
DEPENDABOT_BRANCH_PREFIX = "dependabot/"
BASE = "main"


@dataclass(frozen=True)
class Decision:
    go: bool
    note: str = ""
    head: str = ""
    ref: str = ""


class UpdateGate:
    """The policy, free of I/O: which pull requests this automation may touch."""

    def __init__(self, repository: str, owner_id: int = OWNER_ID, base: str = BASE) -> None:
        self._repository = repository
        self._owner_id = owner_id
        self._base = base

    def decide(self, pr: PullRequest) -> Decision:
        if not (
            pr.state == "open" and pr.head_repo == self._repository and pr.base_ref == self._base
        ):
            return Decision(False, f"Not an open, same-repo PR into {self._base} — nothing to do.")
        dependabot = pr.author_id == DEPENDABOT_ID and pr.head_ref.startswith(
            DEPENDABOT_BRANCH_PREFIX
        )
        if pr.author_id != self._owner_id and not dependabot:
            return Decision(
                False,
                "Only the owner's and Dependabot's PRs are updated here. "
                "For a Renovate PR comment `/rebase`: Renovate then rebases its own PR.",
            )
        if not (is_branch_name(pr.head_ref) and is_commit_id(pr.head_sha)):
            return Decision(False, "The PR branch name or head is not acceptable — nothing to do.")
        return Decision(True, head=pr.head_sha, ref=pr.head_ref)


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
        decision = UpdateGate(repository).decide(client.pull_request(number))
    except GitHubError as error:
        output.error(str(error))
        return 1
    output.set("go", "true" if decision.go else "false")
    if decision.go:
        output.set("head", decision.head)
        output.set("ref", decision.ref)
    else:
        output.set_text("note", decision.note)
    output.notice(f"PR #{number}: {'update' if decision.go else decision.note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
