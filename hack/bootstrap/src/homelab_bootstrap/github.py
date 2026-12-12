"""GitHub App authentication and runner registration tokens.

The App's private key is only ever handed to `openssl` over an inherited pipe; JWTs and
installation tokens live in memory and are registered with the redactor immediately.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast
from urllib.request import HTTPRedirectHandler, Request

from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.inputs import GitHub
from homelab_bootstrap.proc import Runner
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.tls import trust_context

API = "https://api.github.com"
Transport = Callable[[Request], tuple[int, bytes]]


class _NoRedirect(HTTPRedirectHandler):
    """Never follow redirects: the Authorization header must not be replayed elsewhere."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


def default_transport(request: Request) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=trust_context())
    )
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def app_jwt(runner: Runner, github: GitHub, now: float | None = None) -> str:
    issued = int(now if now is not None else time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = {"iat": issued - 60, "exp": issued + 9 * 60, "iss": github.app.app_id}
    signing_input = f"{header}.{_b64url(json.dumps(claims).encode())}"
    signed = runner.run(
        "openssl", "dgst", "-sha256", "-sign", "/dev/fd/{fd:key}",
        input_bytes=signing_input.encode(),
        fds={"key": github.app.private_key.get_secret_value().strip().encode() + b"\n"},
    )  # fmt: skip
    token = f"{signing_input}.{_b64url(signed.stdout_bytes)}"
    REDACTOR.register(token)
    return token


@dataclass
class GitHubClient:
    runner: Runner
    github: GitHub
    transport: Transport = field(default_factory=lambda: default_transport)
    _installation_token: str | None = None

    def _request(self, method: str, path: str, token: str, body: object | None = None) -> object:
        data = json.dumps(body).encode() if body is not None else None
        request = Request(  # noqa: S310 - fixed https API host
            f"{API}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        status, payload = self.transport(request)
        if status >= 300:  # noqa: PLR2004
            endpoint = path.split("?", maxsplit=1)[0]
            raise BootstrapError(f"GitHub API {method} {endpoint} failed (HTTP {status})")
        return json.loads(payload or b"{}")

    def installation_token(self) -> str:
        if self._installation_token is None:
            jwt = app_jwt(self.runner, self.github)
            path = f"/app/installations/{self.github.app.installation_id}/access_tokens"
            reply = cast(dict[str, object], self._request("POST", path, jwt))
            token = str(reply.get("token", ""))
            if not token:
                raise BootstrapError("GitHub did not return an installation token")
            REDACTOR.register(token)
            self._installation_token = token
        return self._installation_token

    def runner_online(self, name: str) -> bool:
        """True if an org runner with this name is registered and online."""
        reply = cast(
            dict[str, object],
            self._request(
                "GET",
                f"/orgs/{self.github.org}/actions/runners?per_page=100",
                self.installation_token(),
            ),
        )
        runners = cast(list[dict[str, object]], reply.get("runners", []))
        return any(r.get("name") == name and r.get("status") == "online" for r in runners)

    def registration_token(self) -> str:
        reply = cast(
            dict[str, object],
            self._request(
                "POST",
                f"/orgs/{self.github.org}/actions/runners/registration-token",
                self.installation_token(),
            ),
        )
        token = str(reply.get("token", ""))
        if not token:
            raise BootstrapError("GitHub did not return a runner registration token")
        REDACTOR.register(token)
        return token
