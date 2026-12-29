"""Label every open pull request with its state, so the PR list says what to do:
approval (below), whether it is in the merge queue, and which checks failed.

    queue/in-queue      the PR is in the merge queue (it is tested there on top of main)
    queue/not-queued    it is not
    failing/<check>     that check failed on the PR's head commit (one label per failed check;
                        gone again when the check passes)

Approval:

An automation PR (Renovate `renovate/*`, Dependabot `dependabot/*`) merges only after the OWNER
approves it. The approval is on one commit and survives a rebase or an update with main (the same
change, see approval_carry.py); any other new commit needs a new approval. The labels:

    approval/required   the owner has not approved this commit: ACTION NEEDED, review and approve
    approval/granted    the owner approved the latest commit (and approved-by/<login> says who)
    approval/outdated   the owner approved an EARLIER commit and the PR changed since (not just
                        rebased onto a newer main): approve the new head again
    approval/not-needed the owner's own PR: it merges automatically

Inputs (environment): GH_TOKEN, GH_REPO, and PR (one pull request) or nothing (every open PR).
Only labels are written; a closed or merged PR keeps the labels it had, which is the record that
the approval was given.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from approval_carry import OWNER_ID, latest_owner_decision, same_change
from github import (
    Environment,
    GitHubClient,
    GitHubError,
    PullRequest,
    Review,
    UrllibTransport,
    pull_request_number,
)
from report import Sanitizer, WorkflowOutput

RENOVATE_ID = 364831651  # houseoperatorapp[bot]
DEPENDABOT_ID = 49699333  # dependabot[bot]
AUTOMATION_BRANCHES = {RENOVATE_ID: "renovate/", DEPENDABOT_ID: "dependabot/"}

REQUIRED = "approval/required"
GRANTED = "approval/granted"
OUTDATED = "approval/outdated"
NOT_NEEDED = "approval/not-needed"
APPROVED_BY = "approved-by/"
STATE_LABELS = {
    REQUIRED: ("d93f0b", "ACTION: the owner has to approve this PR's latest commit"),
    GRANTED: ("0e8a16", "the owner approved the latest commit"),
    OUTDATED: ("fbca04", "ACTION: approved an earlier commit; approve the new head again"),
    NOT_NEEDED: ("ededed", "the owner's own PR: no approval needed, it merges automatically"),
}
APPROVED_BY_COLOR = "0e8a16"
IN_QUEUE = "queue/in-queue"
NOT_QUEUED = "queue/not-queued"
QUEUE_LABELS = {
    IN_QUEUE: ("1d76db", "in the merge queue: tested there on top of main, merges when it passes"),
    NOT_QUEUED: ("ededed", "not in the merge queue"),
}
FAILING = "failing/"
FAILING_COLOR = "b60205"
MAX_LABEL = 50  # GitHub's limit for a label name
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


@dataclass(frozen=True)
class Wanted:
    state: str  # one of STATE_LABELS
    approver: str = ""  # login behind approved-by/<login>, only with GRANTED

    @property
    def labels(self) -> set[str]:
        return {self.state} | ({APPROVED_BY + self.approver} if self.approver else set())


def wanted_labels(
    pr: PullRequest,
    reviews: list[Review],
    repository: str,
    same_change_as: Callable[[str], bool] = lambda _sha: False,
) -> Wanted | None:
    """What the PR should carry; None for a PR this automation has no opinion about.

    `same_change_as(sha)`: does the PR's head make the same change as the approved commit `sha`
    (a rebase)? Then that approval still stands."""
    if pr.head_repo != repository:
        return None
    if pr.author_id == OWNER_ID:
        return Wanted(NOT_NEEDED)
    prefix = AUTOMATION_BRANCHES.get(pr.author_id)
    if prefix is None or not pr.head_ref.startswith(prefix):
        return None
    last = latest_owner_decision(reviews)
    if last is None or last.state != "APPROVED":
        return Wanted(REQUIRED)
    if last.commit_id != pr.head_sha and not same_change_as(last.commit_id):
        return Wanted(OUTDATED)
    return Wanted(GRANTED, last.login if LOGIN.fullmatch(last.login) else "owner")


def failing_label(check: str) -> str:
    """`failing/<check>` with a name GitHub accepts (no slash inside, at most 50 characters)."""
    clean = re.sub(r"[^A-Za-z0-9 .+()-]+", "-", check).strip(" -")
    return (FAILING + clean)[:MAX_LABEL].rstrip(" -")


def label_style(name: str) -> tuple[str, str]:
    if name in STATE_LABELS:
        return STATE_LABELS[name]
    if name in QUEUE_LABELS:
        return QUEUE_LABELS[name]
    if name.startswith(FAILING):
        return FAILING_COLOR, "this check failed on the PR's head commit"
    return APPROVED_BY_COLOR, "approved by the owner"


def apply(
    client: GitHubClient,
    pr: PullRequest,
    wanted: Wanted | None,
    *,
    queued: bool,
    failed: list[str],
    output: WorkflowOutput,
) -> None:
    current = client.labels(pr.number)
    managed = (
        {name for name in current if name.startswith((APPROVED_BY, FAILING))}
        | set(STATE_LABELS)
        | set(QUEUE_LABELS)
    )
    target = {IN_QUEUE if queued else NOT_QUEUED} | {failing_label(name) for name in failed}
    if wanted is not None:
        target |= wanted.labels
    for name in sorted(target - current):
        color, description = label_style(name)
        client.ensure_label(name, color, description)
        client.add_label(pr.number, name)
    for name in sorted((managed & current) - target):
        client.remove_label(pr.number, name)
    output.notice(f"PR #{pr.number}: {', '.join(sorted(target))}")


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
        single = environment.get("PR")
        numbers = [pull_request_number(single)] if single else client.open_pull_requests()
        failures = 0
        for number in numbers:
            try:
                pr = client.pull_request(number)
                if pr.state != "open":
                    continue
                wanted = wanted_labels(
                    pr,
                    client.reviews(number),
                    repository,
                    lambda approved, pr=pr: same_change(client, approved, pr.head_sha),
                )
                apply(
                    client,
                    pr,
                    wanted,
                    queued=client.in_merge_queue(number),
                    failed=client.failed_checks(pr.head_sha),
                    output=output,
                )
            except GitHubError as error:  # one PR must not stop the others
                failures += 1
                output.warning(f"PR #{number}: {error}")
    except GitHubError as error:
        output.error(str(error))
        return 1
    return 1 if failures and single else 0


if __name__ == "__main__":
    sys.exit(main())
