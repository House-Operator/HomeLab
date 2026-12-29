"""Bring a pull-request branch up to date with main: merge main in, fix only safe conflicts.

Run by .github/workflows/update-branch.yaml (a `/rebase` comment from the owner). The branch is
updated with a MERGE of main (the PR is squash-merged anyway, so history does not matter) and the
result is pushed as a fast-forward of the branch. Conflicts are resolved only by a `ConflictRule`
(generated files that can be regenerated); anything else leaves the branch untouched and is
reported, so a human never finds a branch silently changed in a way nobody read.

Inputs (environment, never argv): BRANCH, EXPECTED_HEAD (the head the workflow validated),
REPO_URL, GH_TOKEN (App installation token, sent as an HTTP header via git's env config).
Output: `status` and `message` (markdown) in $GITHUB_OUTPUT.

Security (OWASP A01/A03/A09): every input is validated before use; the token is only ever in the
environment of the git children, is masked together with its base64 form, and never reaches
`uv`; every untrusted string that ends up in a log or a comment goes through `Sanitizer`.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from gitcli import NAME_CHARS, Git, GitError, child_environment, is_branch_name, is_commit_id
from github import GitHubClient, GitHubError, UrllibTransport, pull_request_number
from report import Sanitizer, WorkflowOutput

BASE = "main"
# Second and third attempt when the default merge conflicts and no rule can fix it: the same
# three-way merge with a different diff algorithm, which can merge what the default one reports
# as a conflict (moved or repeated blocks). Real conflicts stay conflicts.
STRATEGIES = ("histogram", "patience")
MAX_LISTED_FILES = 20
GITHUB_HOST = "github.com"
IDENTITY = {
    "GIT_AUTHOR_NAME": "houseoperatorapp[bot]",
    "GIT_AUTHOR_EMAIL": "364831651+houseoperatorapp[bot]@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "houseoperatorapp[bot]",
    "GIT_COMMITTER_EMAIL": "364831651+houseoperatorapp[bot]@users.noreply.github.com",
}


class UpdateError(GitError):
    """Something went wrong that is not a merge conflict (message is safe to show)."""


def is_github_repo_url(value: str) -> bool:
    """`https://github.com/<owner>/<repo>.git` and nothing else (no userinfo, port, query)."""
    parts = urlsplit(value)
    if parts.scheme != "https" or parts.netloc != GITHUB_HOST or parts.query or parts.fragment:
        return False
    segments = parts.path.split("/")
    if len(segments) != 3 or segments[0] != "" or not segments[2].endswith(".git"):  # noqa: PLR2004
        return False
    owner, repo = segments[1], segments[2].removesuffix(".git")
    return all(name and set(name) <= NAME_CHARS for name in (owner, repo))


@dataclass(frozen=True)
class UpdateRequest:
    """What to update. Invalid values cannot be constructed."""

    branch: str
    expected_head: str
    repo_url: str

    def __post_init__(self) -> None:
        if not is_branch_name(self.branch):
            raise UpdateError("the branch name is not acceptable")
        if not is_commit_id(self.expected_head):
            raise UpdateError("EXPECTED_HEAD must be a full 40-hex commit id")
        if not is_github_repo_url(self.repo_url):
            raise UpdateError("REPO_URL must be https://github.com/<owner>/<repo>.git")

    @classmethod
    def from_environment(cls, env: Mapping[str, str]) -> UpdateRequest:
        values: list[str] = []
        for name in ("BRANCH", "EXPECTED_HEAD", "REPO_URL"):
            if not env.get(name):
                raise UpdateError(f"{name} is not set")
            values.append(env[name])
        return cls(*values)


@dataclass(frozen=True)
class Credentials:
    """The App token and everything derived from it, so all of it can be masked."""

    token: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.token:
            raise UpdateError("GH_TOKEN is not set")

    def _basic(self) -> str:
        return base64.b64encode(f"x-access-token:{self.token}".encode()).decode()

    def secrets(self) -> tuple[str, str]:
        """Every form the token can take in a log line."""
        return (self.token, self._basic())

    def header(self) -> str:
        return f"AUTHORIZATION: basic {self._basic()}"

    def environment(self) -> dict[str, str]:
        """git's http.extraheader through GIT_CONFIG_*: in no argv and no file."""
        return {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.https://{GITHUB_HOST}/.extraheader",
            "GIT_CONFIG_VALUE_0": self.header(),
            "GIT_TERMINAL_PROMPT": "0",
            **IDENTITY,
        }


@dataclass(frozen=True)
class Outcome:
    status: str  # up-to-date | updated | conflicts | failed
    message: str
    conflicts: tuple[str, ...] = ()


class ConflictRule(Protocol):
    """Resolves the conflict of one generated file in the working tree (it does not commit)."""

    @property
    def path(self) -> str:
        """The repository-relative file this rule resolves."""
        raise NotImplementedError

    def resolve(self, git: Git) -> None:
        """Rewrite the file in the working tree so it no longer conflicts."""


@dataclass(frozen=True)
class UvLockRule:
    """uv.lock is generated: take main's copy, then re-resolve against the merged pyproject.

    uv runs WITHOUT the token and without the runner's environment, and `--no-build` means no
    package's build code runs during resolution.
    """

    path: str = "uv.lock"
    command: tuple[str, ...] = ("uv", "lock", "--no-build")
    timeout: float = 300.0

    def resolve(self, git: Git) -> None:
        git.run("checkout", f"origin/{BASE}", "--", self.path)
        try:
            done = subprocess.run(  # noqa: S603
                self.command,
                cwd=git.directory,
                env=child_environment(),
                capture_output=True,
                text=True,
                check=False,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            raise UpdateError(f"{self.command[0]} lock timed out") from None
        if done.returncode != 0:
            detail = " ".join(done.stderr.split())[:300]
            raise UpdateError(f"{self.command[0]} lock failed: {detail}")


class BranchApi(Protocol):
    """GitHub's own "update branch": it makes the merge commit itself, so the commit is signed."""

    def update_branch(self, number: int, expected_head: str) -> None:
        """Merge the base into the PR branch; raises GitHubError (422 on a conflict)."""
        raise NotImplementedError


class BranchUpdater:
    """Merges main into one branch of one request and pushes the result."""

    def __init__(
        self,
        git: Git,
        sanitizer: Sanitizer,
        rules: Sequence[ConflictRule] = (UvLockRule(),),
        base: str = BASE,
        *,
        strategies: Sequence[str] = STRATEGIES,
        api: BranchApi | None = None,
        pr: int | None = None,
    ) -> None:
        self._api = api
        self._pr = pr
        self._git = git
        self._sanitizer = sanitizer
        self._rules = {rule.path: rule for rule in rules}
        self._base = base
        self._strategies = tuple(strategies)

    def update(self, request: UpdateRequest) -> Outcome:
        branch = request.branch
        self._fetch(branch)
        head = self._git.out("rev-parse", f"origin/{branch}")
        if head != request.expected_head:
            return Outcome(
                "failed",
                f"`{branch}` moved to `{head[:8]}` since the request (expected "
                f"`{request.expected_head[:8]}`); nothing was changed. Comment `/rebase` again.",
            )
        if self._contains_base(head):
            return Outcome("up-to-date", f"`{branch}` already contains `{self._base}`.")
        return self._via_github(branch, head) or self._merge_locally(branch, head)

    def _merge_locally(self, branch: str, head: str) -> Outcome:
        self._git.run("checkout", "-q", "-B", "work", head)
        merged = self._git.run(
            "merge", "--no-ff", "--no-commit", f"origin/{self._base}", check=False
        )
        resolved: tuple[str, ...] = ()
        if merged.returncode != 0:
            conflicted = self._git.names("diff", "--name-only", "-z", "--diff-filter=U")
            if not conflicted:
                self._abort()
                detail = self._sanitizer.code(merged.stderr)
                raise UpdateError(f"git merge failed: {detail}")
            blocked = self._blocked(conflicted)
            if blocked:
                self._abort()
                retried = self._retry(head)
                if retried:
                    return self._publish(branch, (), retried)
                return self._conflicts(branch, conflicted, blocked, "")
            try:
                resolved = self._resolve(conflicted)
            except GitError as error:
                self._abort()
                return self._conflicts(branch, conflicted, (), str(error))
        return self._publish(branch, resolved)

    def _via_github(self, branch: str, head: str) -> Outcome | None:
        """A clean merge is made by GitHub itself: its merge commit is verified-signed, which the
        signature gate of tofu-plan needs on a PR head. A conflict (422) or any refusal returns None
        and the local merge decides; the commit made there is NOT signed."""
        if self._api is None or self._pr is None:
            return None
        try:
            self._api.update_branch(self._pr, head)
        except GitHubError:
            return None
        return Outcome(
            "updated",
            f"Merged `{self._base}` into `{branch}` through GitHub (signed merge commit)."
            " CI runs again.",
        )

    def _fetch(self, branch: str) -> None:
        self._git.run(
            "fetch",
            "--no-tags",
            "origin",
            f"+refs/heads/{self._base}:refs/remotes/origin/{self._base}",
            f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
        )

    def _contains_base(self, head: str) -> bool:
        done = self._git.run(
            "merge-base", "--is-ancestor", f"origin/{self._base}", head, check=False
        )
        return done.returncode == 0

    def _blocked(self, conflicted: tuple[str, ...]) -> tuple[str, ...]:
        """Conflicted files no rule may fix. One such file stops every automatic fix."""
        return tuple(path for path in conflicted if path not in self._rules)

    def _resolve(self, conflicted: tuple[str, ...]) -> tuple[str, ...]:
        for path in conflicted:
            self._rules[path].resolve(self._git)
            self._git.run("add", "--", path)
        return conflicted

    def _abort(self) -> None:
        self._git.run("merge", "--abort", check=False)

    def _retry(self, head: str) -> str:
        """Merge again with each other diff algorithm: the first that merges cleanly ("" = none)."""
        for strategy in self._strategies:
            self._git.run("checkout", "-q", "-B", "work", head)
            merged = self._git.run(
                "merge",
                "--no-ff",
                "--no-commit",
                "-X",
                strategy,
                f"origin/{self._base}",
                check=False,
            )
            if merged.returncode == 0:
                return strategy
            self._abort()
        return ""

    def _publish(self, branch: str, resolved: tuple[str, ...], strategy: str = "") -> Outcome:
        note = f"\n\nAutomatically regenerated: {', '.join(resolved)}" if resolved else ""
        if strategy:
            note += f"\n\nConflicts resolved by merging with the {strategy} diff algorithm"
        self._git.run(
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            f"Merge {self._base} into {branch}{note}",
        )
        pushed = self._git.run("push", "origin", f"HEAD:refs/heads/{branch}", check=False)
        if pushed.returncode != 0:
            return Outcome(
                "failed",
                f"Could not push to `{branch}`: {self._sanitizer.code(pushed.stderr)} "
                "(changes under `.github/workflows` need the App's `workflows` permission).",
            )
        fixed = f" Regenerated {self._listing(resolved)}." if resolved else ""
        if strategy:
            fixed += f" The conflicts went away with the {strategy} diff algorithm: review it."
        return Outcome("updated", f"Merged `{self._base}` into `{branch}`.{fixed} CI runs again.")

    def _listing(self, paths: Sequence[str]) -> str:
        shown = ", ".join(self._sanitizer.code(path) for path in paths[:MAX_LISTED_FILES])
        extra = len(paths) - MAX_LISTED_FILES
        return shown + (f", … and {extra} more" if extra > 0 else "")

    def _conflicts(
        self, branch: str, conflicted: tuple[str, ...], blocked: tuple[str, ...], failure: str
    ) -> Outcome:
        lines = [
            f"- {self._sanitizer.code(path)}"
            + ("" if path in blocked or failure else " (auto-fixable)")
            for path in conflicted[:MAX_LISTED_FILES]
        ]
        if len(conflicted) > MAX_LISTED_FILES:
            lines.append(f"- … and {len(conflicted) - MAX_LISTED_FILES} more")
        why = (
            f" The automatic fix failed: {self._sanitizer.code(failure)}."
            if failure
            else " Nothing was changed."
        )
        message = (
            f"`{branch}` conflicts with `{self._base}`.{why} Files:\n\n"
            + "\n".join(lines)
            + f"\n\nResolve locally: `git fetch origin && git switch {branch} "
            f"&& git merge origin/{self._base}`, fix the files, push."
        )
        return Outcome("conflicts", message, conflicted)


def run(env: Mapping[str, str], sanitizer: Sanitizer) -> Outcome:
    credentials = Credentials(env.get("GH_TOKEN", ""))
    sanitizer.register(*credentials.secrets())
    request = UpdateRequest.from_environment(env)
    api: BranchApi | None = None
    pr: int | None = None
    if env.get("PR") and env.get("GH_REPO"):
        try:
            pr = pull_request_number(env["PR"])
            api = GitHubClient(UrllibTransport(credentials.token), env["GH_REPO"])
        except GitHubError as error:
            raise UpdateError(f"PR/GH_REPO not acceptable: {error}") from None
    with tempfile.TemporaryDirectory(prefix="update-branch-") as work:
        git = Git(Path(work), credentials.environment())
        git.run("init", "-q")
        git.run("remote", "add", "origin", request.repo_url)
        return BranchUpdater(git, sanitizer, api=api, pr=pr).update(request)


def main(env: Mapping[str, str] | None = None) -> int:
    values = os.environ if env is None else env
    sanitizer = Sanitizer()
    output = WorkflowOutput(sanitizer)
    try:
        outcome = run(values, sanitizer)
    except (GitError, OSError) as error:
        outcome = Outcome("failed", f"Could not update the branch: {sanitizer.code(str(error))}")
    output.set("status", outcome.status)
    output.set_text("message", outcome.message)
    output.notice(f"{outcome.status}: {outcome.message}")
    return 1 if outcome.status == "failed" else 0  # conflicts are reported, not an error


if __name__ == "__main__":
    sys.exit(main())
