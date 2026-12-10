"""Bring a pull-request branch up to date with main: merge main in, fix only safe conflicts.

Run by .github/workflows/update-branch.yaml (a `/rebase` comment from the owner). The branch is
updated with a MERGE of main (the PR is squash-merged anyway, so history does not matter) and the
result is pushed as a fast-forward of the branch. Conflicts are resolved only by the rules in
SAFE_RULES (generated files that can be regenerated); anything else leaves the branch untouched
and is reported, so a human never finds a branch silently changed in a way nobody read.

Inputs (environment, never argv): BRANCH, EXPECTED_HEAD (the head the workflow validated),
REPO_URL, GH_TOKEN (App installation token, sent as an HTTP header via git's env config).
Output: `status` and `message` (markdown) in $GITHUB_OUTPUT.
"""

from __future__ import annotations

import base64
import os
import secrets
import string
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

BASE = "main"
ALNUM = frozenset(string.ascii_letters + string.digits)
BRANCH_CHARS = ALNUM | frozenset("._/-")
HEX = frozenset("0123456789abcdef")
COMMIT_ID_LENGTH = 40
IDENTITY = {
    "GIT_AUTHOR_NAME": "houseoperatorapp[bot]",
    "GIT_AUTHOR_EMAIL": "364831651+houseoperatorapp[bot]@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "houseoperatorapp[bot]",
    "GIT_COMMITTER_EMAIL": "364831651+houseoperatorapp[bot]@users.noreply.github.com",
}


class UpdateError(Exception):
    """Something went wrong that is not a merge conflict (message is safe to show)."""


@dataclass(frozen=True)
class Outcome:
    status: str  # up-to-date | updated | conflicts | failed
    message: str
    conflicts: tuple[str, ...] = field(default_factory=tuple)


@dataclass
class Git:
    """git in one directory; credentials only through the environment."""

    directory: Path
    env: Mapping[str, str]

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=self.directory,
            env={**os.environ, **self.env},
            capture_output=True,
            text=True,
            check=False,
        )
        if check and done.returncode != 0:
            raise UpdateError(f"git {args[0]} failed: {done.stderr.strip()[:500]}")
        return done

    def out(self, *args: str) -> str:
        return self.run(*args).stdout.strip()


Rule = Callable[[Git], None]


def regenerate_uv_lock(git: Git) -> None:
    """uv.lock is generated: take main's copy, then re-resolve against the merged pyproject."""
    git.run("checkout", f"origin/{BASE}", "--", "uv.lock")
    done = subprocess.run(
        ["uv", "lock"],  # noqa: S607
        cwd=git.directory,
        env={**os.environ},
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise UpdateError(f"uv lock failed: {done.stderr.strip()[:300]}")


# file -> how to resolve its conflict. Add a generated file here, never a hand-written one.
SAFE_RULES: dict[str, Rule] = {"uv.lock": regenerate_uv_lock}


def is_branch_name(value: str) -> bool:
    """Plain ref characters only, starting with a letter or digit (never an option or a path)."""
    return bool(value) and value[0] in ALNUM and set(value) <= BRANCH_CHARS and ".." not in value


def is_commit_id(value: str) -> bool:
    return len(value) == COMMIT_ID_LENGTH and set(value) <= HEX


def validate(branch: str, expected_head: str) -> None:
    if not is_branch_name(branch):
        raise UpdateError("the branch name is not acceptable")
    if not is_commit_id(expected_head):
        raise UpdateError("expected_head must be a 40-hex commit")


def update_branch(
    git: Git, branch: str, expected_head: str, rules: Mapping[str, Rule] = SAFE_RULES
) -> Outcome:
    validate(branch, expected_head)
    git.run("fetch", "--no-tags", "origin", f"+refs/heads/{BASE}:refs/remotes/origin/{BASE}",
            f"+refs/heads/{branch}:refs/remotes/origin/{branch}")  # fmt: skip
    head = git.out("rev-parse", f"origin/{branch}")
    if head != expected_head:
        return Outcome(
            "failed",
            f"`{branch}` moved to `{head[:8]}` since the request (expected `{expected_head[:8]}`); "
            "nothing was changed. Comment `/rebase` again.",
        )
    if git.run("merge-base", "--is-ancestor", f"origin/{BASE}", head, check=False).returncode == 0:
        return Outcome("up-to-date", f"`{branch}` already contains `{BASE}`; nothing to do.")

    git.run("checkout", "-q", "-B", "work", head)
    merged = git.run("merge", "--no-ff", "--no-commit", f"origin/{BASE}", check=False)
    conflicted = tuple(sorted(git.out("diff", "--name-only", "--diff-filter=U").splitlines()))
    resolved: list[str] = []
    if merged.returncode != 0:
        if not conflicted:
            git.run("merge", "--abort", check=False)
            raise UpdateError(f"git merge failed: {merged.stderr.strip()[:500]}")
        unsafe = tuple(path for path in conflicted if path not in rules)
        if unsafe:
            git.run("merge", "--abort", check=False)
            return conflict_outcome(branch, conflicted, unsafe)
        try:
            for path in conflicted:
                rules[path](git)
                git.run("add", "--", path)
                resolved.append(path)
        except UpdateError as error:
            git.run("merge", "--abort", check=False)
            return Outcome(
                "conflicts",
                f"`{branch}` conflicts with `{BASE}` in {', '.join(f'`{p}`' for p in conflicted)} "
                f"and the automatic fix failed ({error}). Update the branch by hand.",
                conflicted,
            )
    note = f"\n\nAutomatically regenerated: {', '.join(resolved)}" if resolved else ""
    git.run("-c", "commit.gpgsign=false", "commit", "-q", "-m", f"Merge {BASE} into {branch}{note}")
    pushed = git.run("push", "origin", f"HEAD:refs/heads/{branch}", check=False)
    if pushed.returncode != 0:
        return Outcome(
            "failed",
            f"Could not push to `{branch}`: {pushed.stderr.strip()[:400]}. "
            "(Changes under `.github/workflows` need the App's `workflows` permission.)",
        )
    fixed = f" Regenerated {', '.join(f'`{p}`' for p in resolved)}." if resolved else ""
    return Outcome("updated", f"Merged `{BASE}` into `{branch}`.{fixed} CI runs again.")


def conflict_outcome(branch: str, conflicted: tuple[str, ...], unsafe: tuple[str, ...]) -> Outcome:
    listing = "\n".join(
        f"- `{path}`" + ("" if path in unsafe else " (auto-fixable)") for path in conflicted
    )
    return Outcome(
        "conflicts",
        f"`{branch}` conflicts with `{BASE}`; nothing was changed. Files:\n\n{listing}\n\n"
        "Resolve locally: `git fetch origin && git switch "
        f"{branch} && git merge origin/{BASE}`, fix the files, push.",
        conflicted,
    )


def auth_env(token: str) -> dict[str, str]:
    """git's http.extraheader through GIT_CONFIG_* so the token is in no argv and no file."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
        "GIT_TERMINAL_PROMPT": "0",
        **IDENTITY,
    }


def write_output(outcome: Outcome) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        marker = (
            f"EOF_{secrets.token_hex(8)}"  # the message holds git output: unguessable end marker
        )
        with Path(path).open("a", encoding="utf-8") as handle:
            handle.write(
                f"status={outcome.status}\nmessage<<{marker}\n{outcome.message}\n{marker}\n"
            )
    print(f"{outcome.status}: {outcome.message}")  # noqa: T201


def main() -> int:
    try:
        branch, head = os.environ["BRANCH"], os.environ["EXPECTED_HEAD"]
        url, token = os.environ["REPO_URL"], os.environ["GH_TOKEN"]
        validate(branch, head)
        with tempfile.TemporaryDirectory(prefix="update-branch-") as work:
            git = Git(Path(work), auth_env(token))
            git.run("init", "-q")
            git.run("remote", "add", "origin", url)
            outcome = update_branch(git, branch, head)
    except (KeyError, UpdateError) as error:
        outcome = Outcome("failed", f"Could not update the branch: {error}")
    write_output(outcome)
    return 1 if outcome.status == "failed" else 0  # conflicts are reported, not an error


if __name__ == "__main__":
    sys.exit(main())
