"""Post the result of /rebase on the pull request.

Inputs (environment): GH_TOKEN, GH_REPO, PR, STATUS, MESSAGE, NOTE (the gate's reason for not
going ahead, wins over MESSAGE), GITHUB_SERVER_URL, GITHUB_RUN_ID. Everything that comes from an
earlier step is treated as untrusted: the status is checked against a closed list, the text is
stripped of control characters and secrets and capped, and the run link is rebuilt from validated
parts.
"""

from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from github import (
    Environment,
    GitHubClient,
    GitHubError,
    UrllibTransport,
    pull_request_number,
    repository_name,
)
from report import Sanitizer, WorkflowOutput

STATUSES = frozenset({"up-to-date", "updated", "conflicts", "failed", "skipped"})
# status -> (labels to put on the PR, labels to take off); name -> (colour, description)
LABELS = {
    "branch-updated": ("1d76db", "main was merged into the branch automatically"),
    "merge-conflict": ("d93f0b", "conflicts with main that need a human (see the comment)"),
}
LABELS_FOR_STATUS = {
    "updated": (("branch-updated",), ("merge-conflict",)),
    "up-to-date": ((), ("merge-conflict",)),
    "conflicts": (("merge-conflict",), ()),
}
QUIET = frozenset(
    {"up-to-date", "updated", "skipped"}
)  # AUTO=true (update-open-prs.yaml): nothing worth a comment
FALLBACK = "The update did not finish; see the workflow run."
DEFAULT_SERVER = "https://github.com"


@dataclass(frozen=True)
class RebaseReport:
    status: str
    body: str
    run_url: str

    def render(self) -> str:
        return f"**/rebase** ({self.status}): {self.body}\n\n[workflow run]({self.run_url})\n"


class ReportBuilder:
    def __init__(self, sanitizer: Sanitizer) -> None:
        self._sanitizer = sanitizer

    def build(self, env: Environment) -> RebaseReport:
        status = env.get("STATUS", "skipped")
        text = env.get("NOTE") or env.get("MESSAGE") or FALLBACK
        return RebaseReport(
            status=status if status in STATUSES else "skipped",
            body=self._sanitizer.block(text),
            run_url=self._run_url(env),
        )

    @staticmethod
    def _run_url(env: Environment) -> str:
        server = env.get("GITHUB_SERVER_URL", DEFAULT_SERVER)
        run_id = env.require("GITHUB_RUN_ID")
        if not server.startswith("https://") or not (run_id.isascii() and run_id.isdecimal()):
            raise GitHubError("the run link cannot be built from this environment")
        repository = repository_name(env.require("GH_REPO"))
        return f"{server.rstrip('/')}/{repository}/actions/runs/{run_id}"


def apply_labels(client: GitHubClient, number: int, status: str, output: WorkflowOutput) -> None:
    """Best effort: a label that cannot be set never fails the report."""
    add, remove = LABELS_FOR_STATUS.get(status, ((), ()))
    try:
        for name in add:
            color, description = LABELS[name]
            client.ensure_label(name, color, description)
            client.add_label(number, name)
        for name in remove:
            client.remove_label(number, name)
    except GitHubError as error:
        output.notice(f"PR #{number}: labels not updated ({error})")


def main(env: Mapping[str, str] | None = None, client: GitHubClient | None = None) -> int:
    environment = Environment(os.environ if env is None else env)
    sanitizer = Sanitizer()
    output = WorkflowOutput(sanitizer)
    try:
        if client is None:
            token = environment.require("GH_TOKEN")
            sanitizer.register(token)
            client = GitHubClient(UrllibTransport(token), environment.require("GH_REPO"))
        report = ReportBuilder(sanitizer).build(environment)
        number = pull_request_number(environment.require("PR"))
        apply_labels(client, number, report.status, output)
        text = report.render()
        if environment.get("AUTO") == "true":
            # Automatic runs repeat after every merge to main: say only what needs the owner,
            # and only once per distinct text.
            if report.status in QUIET:
                output.notice(f"PR #{number}: {report.status}, no comment (automatic run)")
                return 0
            marker = f"<!-- rebase:{hashlib.sha256(report.body.encode()).hexdigest()[:16]} -->"
            if client.has_comment(number, marker):
                output.notice(f"PR #{number}: the same {report.status} was already reported")
                return 0
            text = f"{marker}\n{text}"
        client.comment(number, text)
    except GitHubError as error:
        output.error(str(error))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
