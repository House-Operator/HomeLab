"""A minimal, hardened GitHub REST client for the CI helpers (stdlib only).

Security (OWASP A01/A02/A05/A09): HTTPS to api.github.com only, the token only in the
Authorization header (never in a URL, argv or log), redirects are NOT followed (a redirect must
never carry the token to another host), every request has a timeout and a response size cap,
path components are validated before they are placed in a URL, and errors name the request and the
HTTP status but never echo the response body.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol, cast

from gitcli import NAME_CHARS, is_branch_name, is_commit_id

API = "https://api.github.com"
TIMEOUT = 30.0
MAX_RESPONSE = 5_000_000
MAX_PR_DIGITS = 7


class GitHubError(Exception):
    """A GitHub call or a value it returned was not acceptable (message is safe to log)."""


class Environment:
    """The step's environment, read through one place with a precise error for what is missing."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = values

    def require(self, name: str) -> str:
        value = self._values.get(name, "")
        if not value:
            raise GitHubError(f"{name} is not set")
        return value

    def get(self, name: str, default: str = "") -> str:
        return self._values.get(name) or default


def pull_request_number(text: str) -> int:
    """A positive decimal of at most seven ASCII digits (no signs, spaces or unicode digits)."""
    if not (text.isascii() and text.isdecimal() and len(text) <= MAX_PR_DIGITS and int(text) > 0):
        raise GitHubError("the pull request must be a number")
    return int(text)


def repository_name(text: str) -> str:
    """`owner/name` made of plain name characters only."""
    owner, _, name = text.partition("/")
    if not (owner and name and set(owner) <= NAME_CHARS and set(name) <= NAME_CHARS):
        raise GitHubError("the repository must be owner/name")
    return text


class Transport(Protocol):
    def request(self, method: str, path: str, payload: object = None) -> object:
        """Send one API request and return the decoded JSON body."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]  # noqa: ARG002, PLR0917
        return None


@dataclass
class UrllibTransport:
    """The real transport. The token is held privately and is not part of repr()."""

    token: str = field(repr=False)
    base: str = API
    timeout: float = TIMEOUT

    def __post_init__(self) -> None:
        if not self.token:
            raise GitHubError("GH_TOKEN is not set")
        if not self.base.startswith("https://"):
            raise GitHubError("the API base must be https")
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, method: str, path: str, payload: object = None) -> object:
        body = None if payload is None else json.dumps(payload).encode()
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "homelab-ci",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(  # noqa: S310 - https enforced in __post_init__
            f"{self.base}{path}", data=body, headers=headers, method=method
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as error:
            raise GitHubError(f"{method} {path} -> HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise GitHubError(f"{method} {path} failed: {type(error).__name__}") from None
        if len(raw) > MAX_RESPONSE:
            raise GitHubError(f"{method} {path}: response too large")
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise GitHubError(f"{method} {path}: response is not JSON") from None


@dataclass(frozen=True)
class PullRequest:
    number: int
    state: str
    author_id: int
    head_sha: str
    head_ref: str
    head_repo: str  # full name of the head repository ("" when it was deleted)
    base_ref: str


COMPARE_PAGE = 100
FAILED_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
QUEUE_QUERY = (
    "query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name)"
    " { pullRequest(number: $number) { isInMergeQueue } } }"
)


@dataclass(frozen=True)
class Review:
    user_id: int
    login: str
    state: str  # APPROVED, CHANGES_REQUESTED, COMMENTED, DISMISSED, PENDING
    commit_id: str  # the head commit the review was given on


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise GitHubError(f"unexpected {what} in the API response")
    return value  # type: ignore[return-value]


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


class GitHubClient:
    """The few API calls the workflows need, with typed results."""

    def __init__(self, transport: Transport, repository: str) -> None:
        self._transport = transport
        self._repository = repository_name(repository)

    def pull_request(self, number: int) -> PullRequest:
        raw = _mapping(
            self._transport.request("GET", f"/repos/{self._repository}/pulls/{number}"), "pull"
        )
        user = _mapping(raw.get("user"), "user")
        head = _mapping(raw.get("head"), "head")
        base = _mapping(raw.get("base"), "base")
        repo = head.get("repo")
        author = user.get("id")
        if not isinstance(author, int):
            raise GitHubError("the pull request has no author id")
        return PullRequest(
            number=number,
            state=_text(raw.get("state")),
            author_id=author,
            head_sha=_text(head.get("sha")),
            head_ref=_text(head.get("ref")),
            head_repo=_text(_mapping(repo, "head repo").get("full_name")) if repo else "",
            base_ref=_text(base.get("ref")),
        )

    def open_pull_requests(self, base: str = "main") -> list[int]:
        raw = self._transport.request(
            "GET", f"/repos/{self._repository}/pulls?state=open&base={base}&per_page=100"
        )
        if not isinstance(raw, list):
            raise GitHubError("unexpected pull request list in the API response")
        items = cast("list[object]", raw)
        numbers = [_mapping(item, "pull").get("number") for item in items]
        return [n for n in numbers if isinstance(n, int)]

    def reviews(self, number: int) -> list[Review]:
        """The pull request's reviews, oldest first (the last 100 at most)."""
        raw = self._transport.request(
            "GET", f"/repos/{self._repository}/pulls/{number}/reviews?per_page=100"
        )
        if not isinstance(raw, list):
            raise GitHubError("unexpected reviews in the API response")
        found: list[Review] = []
        for item in cast("list[object]", raw):
            review = _mapping(item, "review")
            user = review.get("user")
            user_id = _mapping(user, "reviewer").get("id") if user else None
            if isinstance(user_id, int):
                login = _text(_mapping(user, "reviewer").get("login"))
                found.append(
                    Review(
                        user_id, login, _text(review.get("state")), _text(review.get("commit_id"))
                    )
                )
        return found

    def compare_files(self, base: str, head: str) -> list[Mapping[str, object]] | None:
        """The files `base...head` changes (what a PR with that head would merge), or None when the
        list may be incomplete (a full first page: the API pages and caps it)."""
        raw = self._transport.request(
            "GET", f"/repos/{self._repository}/compare/{base}...{head}?per_page=100"
        )
        files = _mapping(raw, "comparison").get("files")
        if not isinstance(files, list):
            raise GitHubError("unexpected comparison in the API response")
        items = [_mapping(item, "file") for item in cast("list[object]", files)]
        return None if len(items) >= COMPARE_PAGE else items

    def in_merge_queue(self, number: int) -> bool:
        """Is the PR in the merge queue now? (GraphQL only: the REST API has no such field)"""
        owner, name = self._repository.split("/", 1)
        raw = _mapping(
            self._transport.request(
                "POST",
                "/graphql",
                {
                    "query": QUEUE_QUERY,
                    "variables": {"owner": owner, "name": name, "number": number},
                },
            ),
            "graphql response",
        )
        if raw.get("errors"):
            raise GitHubError("the merge queue state could not be read")
        data = _mapping(raw.get("data"), "graphql data")
        repository = _mapping(data.get("repository"), "repository")
        pull = _mapping(repository.get("pullRequest"), "pull request")
        return pull.get("isInMergeQueue") is True

    def failed_checks(self, sha: str) -> list[str]:
        """Names of the checks that failed on this commit (latest run of each; cancelled and
        skipped ones are not failures)."""
        if not is_commit_id(sha):
            raise GitHubError("not a commit id")
        raw = _mapping(
            self._transport.request(
                "GET",
                f"/repos/{self._repository}/commits/{sha}/check-runs?per_page=100&filter=latest",
            ),
            "check runs",
        )
        runs = raw.get("check_runs")
        if not isinstance(runs, list):
            raise GitHubError("unexpected check runs in the API response")
        names = {
            _text(_mapping(run, "check run").get("name"))
            for run in cast("list[object]", runs)
            if _text(_mapping(run, "check run").get("conclusion")) in FAILED_CONCLUSIONS
        }
        return sorted(name for name in names if name)

    def labels(self, number: int) -> set[str]:
        raw = self._transport.request(
            "GET", f"/repos/{self._repository}/issues/{number}/labels?per_page=100"
        )
        if not isinstance(raw, list):
            raise GitHubError("unexpected labels in the API response")
        return {_text(_mapping(item, "label").get("name")) for item in cast("list[object]", raw)}

    def commit_verified(self, sha: str) -> bool:
        if not is_commit_id(sha):
            raise GitHubError("the commit id is not a full 40-hex sha")
        raw = _mapping(
            self._transport.request("GET", f"/repos/{self._repository}/commits/{sha}"), "commit"
        )
        verification = _mapping(_mapping(raw.get("commit"), "commit").get("verification"), "check")
        return verification.get("verified") is True

    def dispatch(self, workflow: str, ref: str, inputs: Mapping[str, str] | None = None) -> None:
        """Start a workflow_dispatch run. `workflow` is a file name, `ref` a branch name."""
        if not (workflow.endswith(".yaml") and set(workflow[:-5]) <= NAME_CHARS):
            raise GitHubError("the workflow must be a plain file name")
        if not is_branch_name(ref):
            raise GitHubError("the ref is not acceptable")
        self._transport.request(
            "POST",
            f"/repos/{self._repository}/actions/workflows/{workflow}/dispatches",
            {"ref": ref, "inputs": dict(inputs or {})},
        )

    def update_branch(self, number: int, expected_head: str) -> None:
        """Ask GitHub to merge the base branch into the PR branch (422 = merge conflict).

        GitHub creates the merge commit itself, so it is verified-signed (a pushed one is not)."""
        if not is_commit_id(expected_head):
            raise GitHubError("the commit id is not a full 40-hex sha")
        self._transport.request(
            "PUT",
            f"/repos/{self._repository}/pulls/{number}/update-branch",
            {"expected_head_sha": expected_head},
        )

    def has_comment(self, number: int, marker: str) -> bool:
        """Does one of the last 100 comments contain `marker`? (no pile-up of repeated reports)"""
        raw = self._transport.request(
            "GET", f"/repos/{self._repository}/issues/{number}/comments?per_page=100"
        )
        if not isinstance(raw, list):
            raise GitHubError("unexpected comments in the API response")
        items = cast("list[object]", raw)
        return any(marker in _text(_mapping(item, "comment").get("body")) for item in items)

    def ensure_label(self, name: str, color: str, description: str) -> None:
        """Create the label unless it exists (the API answers 422 then: not an error here)."""
        try:
            self._transport.request(
                "POST",
                f"/repos/{self._repository}/labels",
                {"name": name, "color": color, "description": description},
            )
        except GitHubError:
            return

    def add_label(self, number: int, name: str) -> None:
        self._transport.request(
            "POST", f"/repos/{self._repository}/issues/{number}/labels", {"labels": [name]}
        )

    def remove_label(self, number: int, name: str) -> None:
        """Take the label off; a PR that does not carry it is not an error."""
        try:
            encoded = urllib.parse.quote(name, safe="")  # a "/" in the name must not split the path
            self._transport.request(
                "DELETE", f"/repos/{self._repository}/issues/{number}/labels/{encoded}"
            )
        except GitHubError:
            return

    def comment(self, number: int, body: str) -> None:
        self._transport.request(
            "POST", f"/repos/{self._repository}/issues/{number}/comments", {"body": body}
        )
