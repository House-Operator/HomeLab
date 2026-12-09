"""A small Vault HTTP client: GitHub OIDC login, KV reads, Kubernetes credentials, snapshots.

Replaces hashicorp/vault-action so no secret passes through step outputs or GITHUB_ENV.
Redirects are never followed (a token must not be replayed to another host) and every token
is registered with the redactor the moment it is known.
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast
from urllib.request import Request

from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.github import default_transport
from homelab_bootstrap.redact import REDACTOR, scrub
from homelab_bootstrap.state import write_atomic

Transport = Callable[[Request], tuple[int, bytes]]
OK = range(200, 300)


def github_oidc_token(env: Mapping[str, str], audience: str, transport: Transport) -> str:
    """The job's OIDC token for `audience` (needs `permissions: id-token: write`)."""
    url, bearer = env.get("ACTIONS_ID_TOKEN_REQUEST_URL"), env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not bearer:
        raise ConfigurationError("no OIDC token available: the job needs `id-token: write`")
    REDACTOR.register(bearer)
    separator = "&" if "?" in url else "?"
    request = Request(  # noqa: S310 - URL provided by the GitHub runner
        f"{url}{separator}audience={urllib.parse.quote(audience, safe='')}",
        headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json"},
    )
    status, body = transport(request)
    value = _json(status, body, "GitHub OIDC token request").get("value")
    if not isinstance(value, str) or not value:
        raise BootstrapError("GitHub OIDC token request returned no token")
    REDACTOR.register(value)
    return value


def _json(status: int, body: bytes, what: str) -> dict[str, object]:
    try:
        data: object = json.loads(body or b"{}")
    except ValueError:
        data = {}
    parsed = cast(dict[str, object], data) if isinstance(data, dict) else {}
    if status not in OK:
        errors = parsed.get("errors")
        detail = (
            "; ".join(str(e) for e in cast(list[object], errors))
            if isinstance(errors, list)
            else ""
        )
        raise BootstrapError(
            scrub(f"{what} failed (HTTP {status}){': ' + detail if detail else ''}")
        )
    return parsed


@dataclass(frozen=True)
class Lease:
    token: str
    lease_id: str


@dataclass
class VaultClient:
    addr: str
    transport: Transport = field(default_factory=lambda: default_transport)
    token: str | None = None

    def _call(self, method: str, path: str, body: object | None = None) -> tuple[int, bytes]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["X-Vault-Token"] = self.token
        data = json.dumps(body).encode() if body is not None else None
        request = Request(  # noqa: S310 - fixed LAN Vault address
            f"{self.addr}/v1/{path}", data=data, method=method, headers=headers
        )
        return self.transport(request)

    def login_jwt(self, mount: str, role: str, jwt: str) -> None:
        status, body = self._call("POST", f"auth/{mount}/login", {"role": role, "jwt": jwt})
        auth = _json(status, body, "Vault login").get("auth")
        token = (
            cast(dict[str, object], auth).get("client_token") if isinstance(auth, dict) else None
        )
        if not isinstance(token, str) or not token:
            raise BootstrapError("Vault login returned no token")
        REDACTOR.register(token)
        self.token = token

    def read_kv(self, mount: str, path: str) -> dict[str, str]:
        """All fields of a KV v2 secret; every value is registered with the redactor."""
        status, body = self._call("GET", f"{mount}/data/{path}")
        outer = _json(status, body, f"Vault read {mount}/{path}").get("data")
        inner = cast(dict[str, object], outer).get("data") if isinstance(outer, dict) else None
        if not isinstance(inner, dict):
            raise BootstrapError(f"Vault secret {mount}/{path} is empty")
        fields = {k: str(v) for k, v in cast(dict[str, object], inner).items()}
        REDACTOR.register(*fields.values())
        return fields

    def kubernetes_credentials(self, role: str, namespace: str) -> Lease:
        """A throw-away ServiceAccount token; Vault deletes the account when the lease ends."""
        status, body = self._call(
            "POST", f"kubernetes/creds/{role}", {"kubernetes_namespace": namespace}
        )
        parsed = _json(status, body, f"Vault kubernetes/creds/{role}")
        data = parsed.get("data")
        token = (
            cast(dict[str, object], data).get("service_account_token")
            if isinstance(data, dict)
            else None
        )
        lease = parsed.get("lease_id")
        if not isinstance(token, str) or not isinstance(lease, str):
            raise BootstrapError(f"Vault kubernetes/creds/{role} returned no token")
        REDACTOR.register(token)
        return Lease(token=token, lease_id=lease)

    def raft_snapshot(self, destination: Path) -> int:
        status, body = self._call("GET", "sys/storage/raft/snapshot")
        if status not in OK:
            raise BootstrapError(f"Vault raft snapshot failed (HTTP {status})")
        if not body:
            raise BootstrapError("Vault raft snapshot is empty")
        write_atomic(destination, body)
        return len(body)

    def revoke_self(self) -> None:
        """Revoking the token revokes its leases, which deletes the minted ServiceAccounts."""
        status, _ = self._call("POST", "auth/token/revoke-self")
        if status not in OK:
            raise BootstrapError(f"Vault token revoke failed (HTTP {status})")
        self.token = None
