"""GitHub API access for the mirror branch (stdlib HTTP, pydantic payloads).

The mirror commit is created with the GraphQL `createCommitOnBranch` mutation, which GitHub
signs itself ("Verified"), so the repo's signed-commit policy holds without any signing key or
git credentials on the runner. The token is a `SecretStr`; it is unwrapped only into the
Authorization header, and requests never follow redirects (which would replay that header).
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from k3d_ci.config import CiRef
from k3d_ci.errors import ConfigurationError, K3dCiError
from k3d_ci.models import Lenient, Text
from k3d_ci.secure_http import api_opener, require_https
from k3d_ci.yamlio import get_in

API_VERSION = "2022-11-28"
REQUEST_TIMEOUT_SECONDS = 60
UNPROCESSABLE = 422
NOT_FOUND = 404
NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
COMMIT_MUTATION = """
mutation($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid url } }
}
"""


class GitHubApiError(K3dCiError):
    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(f"GitHub API {status or 'request'} failed: {message}")
        self.status = status
        self.message = message


class GitHubRepository(BaseModel):
    model_config = ConfigDict(frozen=True)

    owner: str
    name: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @classmethod
    def parse(cls, full_name: str) -> GitHubRepository:
        """`owner/name`, restricted to the characters GitHub allows."""
        owner, separator, name = full_name.partition("/")
        if not (separator and _valid_name(owner) and _valid_name(name)):
            raise ConfigurationError(f"not a GitHub repository (owner/name): {full_name!r}")
        return cls(owner=owner, name=name)

    @classmethod
    def from_remote_url(cls, url: str) -> GitHubRepository:
        """From `https://github.com/<owner>/<name>.git` or `git@github.com:<owner>/<name>.git`."""
        path = url.partition(":")[2] if url.startswith("git@") else urlsplit(url).path
        return cls.parse(path.strip("/").removesuffix(".git"))


def _valid_name(text: str) -> bool:
    return bool(text) and set(text) <= NAME_CHARS and text not in {".", ".."}


class FileAddition(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    contents: str  # base64

    @classmethod
    def read(cls, tree: Path, path: str) -> FileAddition:
        contents = base64.b64encode((tree / path).read_bytes()).decode("ascii")
        return cls(path=path, contents=contents)


class FileDeletion(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str


class FileChanges(BaseModel):
    model_config = ConfigDict(frozen=True)

    additions: tuple[FileAddition, ...] = ()
    deletions: tuple[FileDeletion, ...] = ()

    @classmethod
    def from_tree(
        cls, tree: Path, *, changed: Sequence[str], deleted: Sequence[str]
    ) -> FileChanges:
        return cls(
            additions=tuple(FileAddition.read(tree, path) for path in changed),
            deletions=tuple(FileDeletion(path=path) for path in deleted),
        )


class _GraphQLError(Lenient):
    message: Text = ""


class _GraphQLResponse(Lenient):
    data: dict[str, Any] = Field(default_factory=dict)
    errors: tuple[_GraphQLError, ...] = ()


class _ApiMessage(Lenient):
    message: Text = ""


class GitHubClient:
    def __init__(
        self,
        *,
        token: SecretStr,
        repository: GitHubRepository,
        api_url: str,
        graphql_url: str,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        self._token = token
        self._repository = repository
        self._api_url = require_https(api_url)
        self._graphql_url = require_https(graphql_url)
        self._opener = opener or api_opener()

    def set_branch(self, ref: CiRef, sha: str) -> None:
        """Create the branch at `sha`, or force it back there if a killed run left it behind."""
        try:
            self._rest("POST", "git/refs", {"ref": ref.qualified, "sha": sha})
        except GitHubApiError as error:
            if error.status != UNPROCESSABLE or "already exists" not in error.message:
                if "does not exist" in error.message:
                    raise GitHubApiError(
                        error.status, f"commit {sha} is not on GitHub; push it first"
                    ) from None
                raise
            self._rest("PATCH", self._ref_path(ref), {"sha": sha, "force": True})

    def delete_branch(self, ref: CiRef) -> bool:
        try:
            self._rest("DELETE", self._ref_path(ref), None)
        except GitHubApiError as error:
            if error.status in {NOT_FOUND, UNPROCESSABLE}:
                return False
            raise
        return True

    def commit_files(self, ref: CiRef, *, parent: str, headline: str, changes: FileChanges) -> str:
        """Append one commit with `changes` on top of `parent`; returns its (signed) oid."""
        variables = {
            "input": {
                "branch": {
                    "repositoryNameWithOwner": self._repository.full_name,
                    "branchName": ref.name,
                },
                "expectedHeadOid": parent,
                "message": {"headline": headline},
                "fileChanges": changes.model_dump(),
            }
        }
        response = self._graphql(COMMIT_MUTATION, variables)
        oid = get_in(response.data, "createCommitOnBranch", "commit", "oid")
        if not isinstance(oid, str) or not oid:
            raise GitHubApiError(None, "createCommitOnBranch returned no commit")
        return oid

    def _ref_path(self, ref: CiRef) -> str:
        return f"git/refs/{quote(f'heads/{ref.name}', safe='/')}"

    def _rest(self, method: str, path: str, payload: object | None) -> object:
        url = f"{self._api_url}/repos/{self._repository.full_name}/{path}"
        return self._send(method, url, payload)

    def _graphql(self, query: str, variables: dict[str, Any]) -> _GraphQLResponse:
        raw = self._send("POST", self._graphql_url, {"query": query, "variables": variables})
        try:
            response = _GraphQLResponse.model_validate(raw)
        except ValidationError as error:
            raise GitHubApiError(None, "unexpected GraphQL response") from error
        if response.errors:
            raise GitHubApiError(None, "; ".join(error.message for error in response.errors))
        return response

    def _send(self, method: str, url: str, payload: object | None) -> object:
        request = urllib.request.Request(  # noqa: S310 - https enforced by require_https
            url,
            data=None if payload is None else json.dumps(payload).encode(),
            method=method,
            headers={
                "Authorization": f"Bearer {self._token.get_secret_value()}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "homelab-k3d-ci",
            },
        )
        try:
            with self._opener.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                body: bytes = response.read()
        except urllib.error.HTTPError as error:
            # `from None`: the HTTPError carries the request, Authorization header included.
            raise GitHubApiError(error.code, _api_message(error)) from None
        except urllib.error.URLError as error:
            raise GitHubApiError(None, f"unreachable: {error.reason}") from None
        return json.loads(body) if body else None


def _api_message(error: urllib.error.HTTPError) -> str:
    try:
        return _ApiMessage.model_validate_json(error.read()).message or str(error.reason)
    except (ValidationError, OSError):
        return str(error.reason)
