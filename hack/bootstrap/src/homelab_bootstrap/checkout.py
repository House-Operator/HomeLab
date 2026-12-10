"""The tool deploys only what is on origin/main: refuse any other checkout, fetch the latest.

A cold start applies whatever the working tree holds, so the checkout must be `main`, equal to
`origin/main`, with no edits to tracked files. On another branch the operator is asked whether to
switch; a `main` that is behind is fast-forwarded and the run stops once, because the tool's own
code may just have changed (the next start loads the new version).
"""

from __future__ import annotations

from pathlib import Path

from homelab_bootstrap.console import log
from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.guided import Guide
from homelab_bootstrap.proc import Runner

BRANCH = "main"
REMOTE = "origin"
FETCH_TIMEOUT = 120.0


def _git(runner: Runner, repo: Path, *args: str, check: bool = True) -> str:
    # Local checkout housekeeping, not a change to the lab: runs in plan mode too.
    result = runner.run("git", "-C", str(repo), *args, check=check, timeout=FETCH_TIMEOUT)
    return result.stdout.strip()


def ensure_latest_main(runner: Runner, guide: Guide, repo: Path) -> None:
    """Make `repo` an up-to-date `main`, or raise ConfigurationError saying what to do."""
    _git(runner, repo, "rev-parse", "--git-dir")  # not a git checkout: CommandError, clearly
    fetched = runner.run(
        "git", "-C", str(repo), "fetch", "--prune", REMOTE, BRANCH, check=False,
        timeout=FETCH_TIMEOUT,
    )  # fmt: skip
    if not fetched.ok:
        raise ConfigurationError(
            f"cannot fetch {REMOTE}/{BRANCH}; the tool only runs from a verified, current main. "
            "Check the network and your git credentials."
        )
    branch = _git(runner, repo, "rev-parse", "--abbrev-ref", "HEAD")
    if _git(runner, repo, "status", "--porcelain", "--untracked-files=no"):
        raise ConfigurationError(
            f"{repo} has uncommitted changes to tracked files; commit, stash or discard them "
            f"so the tool deploys exactly {REMOTE}/{BRANCH}."
        )
    if branch != BRANCH:
        question = f"This checkout is on '{branch}', but the tool must run from {BRANCH}. Switch?"
        if not guide.confirm(question):
            raise ConfigurationError(
                f"run it from {BRANCH}: `git -C {repo} switch {BRANCH}` (and `git pull --ff-only`)"
            )
        _git(runner, repo, "switch", BRANCH)
    ahead, behind = (
        int(n) for n in _git(
            runner, repo, "rev-list", "--left-right", "--count", f"{BRANCH}...{REMOTE}/{BRANCH}"
        ).split()
    )  # fmt: skip
    if ahead:
        raise ConfigurationError(
            f"local {BRANCH} has {ahead} commit(s) that are not on {REMOTE}/{BRANCH}; the tool "
            f"deploys only what is on {REMOTE}. Push or drop them first."
        )
    if behind:
        _git(runner, repo, "merge", "--ff-only", f"{REMOTE}/{BRANCH}")
        raise ConfigurationError(
            f"updated {BRANCH} by {behind} commit(s) from {REMOTE}; run the command again so "
            "the new version of the tool is used."
        )
    log.info(
        "%s is at %s, up to date with %s",
        BRANCH,
        _git(runner, repo, "rev-parse", "--short", "HEAD"),
        REMOTE,
    )
