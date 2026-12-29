"""Does the owner's approval still cover this pull request's head commit?

An approval is given on one commit. A rebase or "update with main" makes a NEW commit with the
SAME change, and nobody should have to approve that again. So an approval of an earlier commit
still counts when the pull request changes exactly the same lines as that commit did: the files
and their added/removed lines are compared (hunk positions are ignored, because main moving on
shifts them). Anything else — another version, another file, a conflict fix, a diff the API cannot
show in full, an approved commit that is gone — needs a new approval.

Run as a step (inputs: GH_TOKEN, GH_REPO, PR) it writes `covered` (true/false), `approved` (the
approved commit) and `how` (current, carried, outdated, none) to $GITHUB_OUTPUT. approval_labels.py
uses the same functions.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Mapping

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

OWNER_ID = 20031065  # ogizhelev
DECIDING = frozenset(
    {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
)  # COMMENTED/PENDING decide nothing
BASE = "main"


def latest_owner_decision(reviews: list[Review]) -> Review | None:
    decisions = [r for r in reviews if r.user_id == OWNER_ID and r.state in DECIDING]
    return decisions[-1] if decisions else None


def change_signature(files: list[Mapping[str, object]] | None) -> str | None:
    """A hash of WHAT changed (file, status, added/removed lines); None when that is unknowable."""
    if files is None:
        return None
    entries: list[object] = []
    for file in files:
        name, status, patch = file.get("filename"), file.get("status"), file.get("patch")
        if not isinstance(name, str) or not isinstance(status, str):
            return None
        if not isinstance(patch, str):
            return None  # binary or too large to show: cannot be compared line by line
        changed = [
            line
            for line in patch.splitlines()
            if line[:1] in "+-" and not line.startswith(("+++", "---"))
        ]
        entries.append([name, file.get("previous_filename"), status, changed])
    entries.sort(key=json.dumps)
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def same_change(client: GitHubClient, old: str, new: str, base: str = BASE) -> bool:
    """Do the commits `old` and `new` make the same change relative to main?"""
    try:
        before = change_signature(client.compare_files(base, old))
        after = change_signature(client.compare_files(base, new))
    except GitHubError:
        return False  # e.g. the old commit was garbage-collected: ask for a new approval
    return before is not None and before == after


def coverage(client: GitHubClient, pr: PullRequest, reviews: list[Review]) -> tuple[str, str]:
    """(how, approved commit): how is current, carried, outdated or none."""
    last = latest_owner_decision(reviews)
    if last is None or last.state != "APPROVED":
        return "none", ""
    if last.commit_id == pr.head_sha:
        return "current", last.commit_id
    if same_change(client, last.commit_id, pr.head_sha):
        return "carried", last.commit_id
    return "outdated", last.commit_id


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
        pr = client.pull_request(number)
        how, approved = coverage(client, pr, client.reviews(number))
    except GitHubError as error:
        output.error(str(error))
        return 1
    output.set("covered", "true" if how in ("current", "carried") else "false")
    output.set("how", how)
    output.set("approved", approved)
    output.notice(f"PR #{number}: approval {how} (approved commit {approved[:12] or 'none'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
