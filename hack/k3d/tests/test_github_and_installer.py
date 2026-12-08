from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any, override

import pytest
from pydantic import SecretStr

from k3d_ci.config import CiRef, K3dRelease
from k3d_ci.errors import ConfigurationError, VerificationError
from k3d_ci.github import FileChanges, GitHubApiError, GitHubClient, GitHubRepository
from k3d_ci.installer import K3dInstaller, current_platform

TOKEN = SecretStr("ghs_example_not_a_real_token")
REF = CiRef.of("ci/k3d/5-1-1")


class FakeOpener(urllib.request.OpenerDirector):
    """Replays canned responses: (status, JSON body) for the API, raw bytes for downloads."""

    def __init__(self, *responses: tuple[int, object] | bytes) -> None:
        super().__init__()
        self._responses = list(responses)
        self.requests: list[urllib.request.Request] = []

    @override
    def open(
        self,
        fullurl: str | urllib.request.Request,
        data: object = None,
        timeout: float | None = None,
    ) -> Any:
        request = (
            fullurl
            if isinstance(fullurl, urllib.request.Request)
            else urllib.request.Request(fullurl)
        )
        self.requests.append(request)
        response = self._responses.pop(0)
        if isinstance(response, bytes):
            return io.BytesIO(response)
        status, body = response
        payload = json.dumps(body).encode()
        if status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, status, "error", Message(), io.BytesIO(payload)
            )
        return io.BytesIO(payload)

    def sent(self, index: int) -> Any:
        data = self.requests[index].data
        return json.loads(data) if isinstance(data, bytes) else None


def client(opener: FakeOpener) -> GitHubClient:
    return GitHubClient(
        token=TOKEN,
        repository=GitHubRepository.parse("House-Operator/HomeLab"),
        api_url="https://api.github.com",
        graphql_url="https://api.github.com/graphql",
        opener=opener,
    )


def test_set_branch_creates_or_force_resets_the_ref() -> None:
    opener = FakeOpener((201, {}))
    client(opener).set_branch(REF, "abc")
    assert opener.sent(0) == {"ref": "refs/heads/ci/k3d/5-1-1", "sha": "abc"}
    assert opener.requests[0].get_header("Authorization") == f"Bearer {TOKEN.get_secret_value()}"

    opener = FakeOpener((422, {"message": "Reference already exists"}), (200, {}))
    client(opener).set_branch(REF, "abc")
    assert opener.requests[1].get_method() == "PATCH"
    assert opener.requests[1].full_url.endswith("/git/refs/heads/ci/k3d/5-1-1")
    assert opener.sent(1) == {"sha": "abc", "force": True}


def test_an_unpushed_parent_is_reported_clearly() -> None:
    opener = FakeOpener((422, {"message": "Object does not exist"}))
    with pytest.raises(GitHubApiError) as raised:
        client(opener).set_branch(REF, "abc")
    assert "push it first" in str(raised.value)


def test_commit_files_sends_a_signed_commit_mutation() -> None:
    opener = FakeOpener((200, {"data": {"createCommitOnBranch": {"commit": {"oid": "f00d"}}}}))
    changes = FileChanges.model_validate(
        {"additions": [{"path": "a.yaml", "contents": "YQ=="}], "deletions": [{"path": "b.yaml"}]}
    )
    assert client(opener).commit_files(REF, parent="abc", headline="h", changes=changes) == "f00d"
    sent = opener.sent(0)["variables"]["input"]
    assert sent["branch"] == {
        "repositoryNameWithOwner": "House-Operator/HomeLab",
        "branchName": REF.name,
    }
    assert sent["expectedHeadOid"] == "abc"
    assert sent["fileChanges"]["deletions"] == [{"path": "b.yaml"}]


def test_errors_never_include_the_token() -> None:
    opener = FakeOpener((401, {"message": "Bad credentials"}))
    with pytest.raises(GitHubApiError) as raised:
        client(opener).set_branch(REF, "abc")
    assert "Bad credentials" in str(raised.value)
    assert TOKEN.get_secret_value() not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__

    opener = FakeOpener((200, {"errors": [{"message": "Expected branch head mismatch"}]}))
    with pytest.raises(GitHubApiError):
        client(opener).commit_files(REF, parent="abc", headline="h", changes=FileChanges())


def test_delete_branch_tolerates_a_missing_branch() -> None:
    assert client(FakeOpener((204, None))).delete_branch(REF)
    assert not client(FakeOpener((404, {"message": "Not Found"}))).delete_branch(REF)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/House-Operator/HomeLab.git",
        "git@github.com:House-Operator/HomeLab.git",
        "https://github.com/House-Operator/HomeLab",
    ],
)
def test_repository_from_remote_urls(url: str) -> None:
    assert GitHubRepository.from_remote_url(url).full_name == "House-Operator/HomeLab"


@pytest.mark.parametrize("name", ["HomeLab", "a/b/c", "a/..", "a/b?x=1", "/b"])
def test_repository_names_are_strict(name: str) -> None:
    with pytest.raises(ConfigurationError):
        GitHubRepository.parse(name)


BINARY = b"\x7fELF fake k3d"
RELEASE = K3dRelease(version="v0.0.1", sha256={"linux-amd64": hashlib.sha256(BINARY).hexdigest()})


def test_installer_verifies_and_installs_atomically(tmp_path: Path) -> None:
    installed = K3dInstaller(
        RELEASE, platform_name="linux-amd64", opener=FakeOpener(BINARY)
    ).install(tmp_path)
    assert installed.read_bytes() == BINARY
    assert installed.stat().st_mode & 0o777 == 0o755
    assert sorted(path.name for path in tmp_path.iterdir()) == ["k3d"]


def test_installer_rejects_a_tampered_download(tmp_path: Path) -> None:
    opener = FakeOpener(b"tampered")
    with pytest.raises(VerificationError):
        K3dInstaller(RELEASE, platform_name="linux-amd64", opener=opener).install(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_installer_refuses_unpinned_platforms(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        K3dInstaller(RELEASE, platform_name="plan9-mips").install(tmp_path)


def test_platform_names_match_k3d_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    assert current_platform() == "linux-amd64"
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    assert current_platform() == "darwin-arm64"
