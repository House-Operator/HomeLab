"""Refuse to continue unless the workflow's commit is verified-signed (a gate before Vault).

Inputs (environment): GH_TOKEN, GH_REPO, SHA. Exit 1 when the commit is unsigned, unknown or the
API cannot be reached: failing closed is the point.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

from github import Environment, GitHubClient, GitHubError, UrllibTransport
from report import Sanitizer, WorkflowOutput


class SignatureGate:
    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def require(self, sha: str) -> None:
        if not self._client.commit_verified(sha):
            raise GitHubError(
                f"Commit {sha[:12]} is not verified-signed — refusing to fetch Vault secrets."
            )


def main(env: Mapping[str, str] | None = None, client: GitHubClient | None = None) -> int:
    environment = Environment(os.environ if env is None else env)
    sanitizer = Sanitizer()
    output = WorkflowOutput(sanitizer)
    try:
        if client is None:
            token = environment.require("GH_TOKEN")
            sanitizer.register(token)
            client = GitHubClient(UrllibTransport(token), environment.require("GH_REPO"))
        SignatureGate(client).require(environment.require("SHA"))
    except GitHubError as error:
        output.error(str(error))
        return 1
    print("Commit signature verified.")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main())
