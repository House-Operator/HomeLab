# pyright: basic
from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request

import pytest

from homelab_backup import session as session_module
from homelab_bootstrap.proc import Call, Result, Runner
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.state_store import (
    PreconditionFailedError,
    StateStore,
    StoredObject,
)

# Fixture secrets: none may ever show up in argv, logs or files that outlive the session.
SECRETS = {
    "vault_token": "hvs.CAESIFAKEclienttokenFAKEFAKEFAKE",
    "oidc_jwt": "eyJhbGciOiJSUzI1NiJ9.fakeoidcpayload.fakesig",
    "oidc_bearer": "ghs_fakeRequestBearerToken12345",
    "k8s_token": "eyJhbGciOiJSUzI1NiJ9.fakek8stokenpayload.k8ssig",
    "restic_password": "restic-fixture-passphrase-1",
    "r2_secret": "r2-fixture-secret-access-key-value",
    "r2_key_id": "r2fixtureaccesskeyid",
    "talos_key": "TALOSFIXTUREKEYMATERIAL",
    "sealed_key_data": "c2VhbGVkLWZpeHR1cmUta2V5LWRhdGE=",
}
TFVARS = 'cluster = {\n  vip      = "10.10.4.16"\n  endpoint = "https://10.10.4.16:6443"\n}\n'
KV = {
    "r2": {
        "s3_api": "https://acct.r2.cloudflarestorage.com",
        "bucket": "homelab-bkt",
        "access_key_id": SECRETS["r2_key_id"],
        "secret_access_key": SECRETS["r2_secret"],
    },
    "restic": {"password": SECRETS["restic_password"]},
    "talos-backup": {
        "talosconfig": f"context: x\ncontexts:\n  x:\n    key: {SECRETS['talos_key']}\n"
    },
}
BEGIN, END = "-----BEGIN ", "-----END "  # PEMs are assembled at runtime (secret scanners)
SEALED_CRT = f"{BEGIN}CERTIFICATE-----\nZml4dHVyZS1jZXJ0\n{END}CERTIFICATE-----"
SEALED_KEY = f"{BEGIN}PRIVATE KEY-----\n{SECRETS['sealed_key_data']}\n{END}PRIVATE KEY-----"
SEALED_KV = {
    "sealed-secrets-keyabc": {"tls.crt": SEALED_CRT, "tls.key": SEALED_KEY},
    # stored base64-encoded: must be accepted too
    "sealed-secrets-keyxyz": {
        "tls.crt": base64.b64encode(SEALED_CRT.encode()).decode(),
        "tls.key": base64.b64encode(SEALED_KEY.encode()).decode(),
    },
    "grafana-admin": {"password": "must-never-be-read"},
}


@dataclass
class FakeVault:
    """Answers Vault + GitHub OIDC requests; remembers what was asked."""

    requests: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    revoked: bool = False
    login_status: int = 200
    revoke_status: int = 204
    no_sealed_keys: bool = False
    tokens_seen: list[str] = field(default_factory=list[str])

    def __call__(self, request: Request) -> tuple[int, bytes]:
        path = request.full_url.split("://", 1)[1].split("/", 1)[1]
        self.requests.append((request.get_method(), path))
        token = request.get_header("X-vault-token")
        if token:
            self.tokens_seen.append(token)
        if path.startswith("oidc?"):
            return 200, json.dumps({"value": SECRETS["oidc_jwt"]}).encode()
        if path == "v1/auth/github-actions/login":
            if self.login_status != 200:
                return self.login_status, json.dumps({"errors": ["permission denied"]}).encode()
            return 200, json.dumps({"auth": {"client_token": SECRETS["vault_token"]}}).encode()
        if path.startswith("v1/house-operator/metadata/k8s-secrets/kube-system"):
            keys = [] if self.no_sealed_keys else list(SEALED_KV)
            return 200, json.dumps({"data": {"keys": keys}}).encode()
        if path.startswith("v1/house-operator/data/k8s-secrets/kube-system/"):
            name = path.rsplit("/", 1)[1]
            return 200, json.dumps({"data": {"data": SEALED_KV[name]}}).encode()
        if path.startswith("v1/house-operator/data/"):
            name = path.rsplit("/", 1)[1]
            return 200, json.dumps({"data": {"data": KV[name]}}).encode()
        if path == "v1/sys/storage/raft/snapshot":
            return 200, b"\x1f\x8bFAKE-RAFT-SNAPSHOT"
        if path == "v1/auth/token/revoke-self":
            self.revoked = self.revoke_status == 204
            return self.revoke_status, b""
        return 404, b'{"errors":["unsupported path"]}'


@dataclass
class FakeRunner(Runner):
    snapshots: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    backed_up: list[tuple[tuple[str, ...], bytes]] = field(
        default_factory=list[tuple[tuple[str, ...], bytes]]
    )
    seen_env: list[Mapping[str, str]] = field(default_factory=list[Mapping[str, str]])
    repo_exists: bool = True
    key_age_days: int | None = 10  # what `openssl x509 -startdate` reports (None: garbage)
    forgotten: list[str] = field(default_factory=list[str])
    counter: int = 0

    def which(self, tool: str) -> str | None:
        return f"/fake/{tool}"

    def _new_snapshot(self, tag: str) -> str:
        self.counter += 1
        snapshot = f"snap{self.counter:04d}"
        self.snapshots.setdefault(tag, []).append(snapshot)
        return snapshot

    def run(  # type: ignore[override]
        self,
        tool,
        *args,
        input_text=None,
        input_bytes=None,
        fds=None,
        env=None,
        cwd=None,
        timeout=0,
        check=True,
        mutating=False,
    ) -> Result:
        self.calls.append(Call(tool, args, mutating))
        self.seen_env.append(dict(env or {}))
        if tool == "restic":
            if args[:2] == ("cat", "config"):
                return Result(0 if self.repo_exists else 1, "", "")
            if args[0] == "init":
                self.repo_exists = True
            elif args[0] == "snapshots":
                tag = args[args.index("--tag") + 1]
                ids = self.snapshots.get(tag, [])
                if "--json" in args:
                    return Result(
                        0, json.dumps([{"id": i} for i in ids], separators=(",", ":")), ""
                    )
                return Result(0, f"ID Time\n{len(ids)} snapshots", "")
            elif args[0] == "backup":
                data = input_bytes if "--stdin" in args else Path(args[-1]).read_bytes()
                self.backed_up.append((args, data or b""))
                tags = [args[i + 1] for i, a in enumerate(args) if a == "--tag"]
                self._new_snapshot(tags[-1])
            elif args[0] == "forget" and not args[1].startswith("--"):
                self.forgotten.append(args[1])
                for ids in self.snapshots.values():
                    if args[1] in ids:
                        ids.remove(args[1])
        elif tool == "openssl":
            if self.key_age_days is None:
                return Result(0, "notBefore=garbage", "")
            started = datetime.now(UTC) - timedelta(days=self.key_age_days)
            return Result(0, f"notBefore={started.strftime('%b %d %H:%M:%S %Y')} GMT\n", "")
        elif tool == "talosctl":
            Path(args[-1]).write_bytes(b"FAKE-ETCD-SNAPSHOT")
        return Result(0, "", "")


@pytest.fixture(autouse=True)
def _redactor() -> None:
    REDACTOR.clear()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    (path / "tofu/clusters/prod").mkdir(parents=True)
    (path / "tofu/clusters/prod/talos_cluster.auto.tfvars").write_text(TFVARS)
    return path


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir()
    return {
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_RUN_ID": "4242",
        "ACTIONS_ID_TOKEN_REQUEST_URL": "http://oidc/oidc?x=1",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": SECRETS["oidc_bearer"],
    }


def assert_no_secret_in_argv(runner: FakeRunner) -> None:
    for call in runner.calls:
        line = " ".join((call.tool, *call.args))
        for name, value in SECRETS.items():
            assert value not in line, f"{name} leaked into argv: {line[:80]}"


def make_zip(members: dict[str, bytes] | None = None) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in (
            members or {"database.db": b"{}", "coordinator_backup.json": b"{}"}
        ).items():
            archive.writestr(name, data)
    return buffer.getvalue()


@dataclass
class FakeSocket:
    """A Zigbee2MQTT frontend websocket: noise first, then the answer to our request."""

    zip_bytes: bytes = field(default_factory=make_zip)
    status: str = "ok"
    answer: bool = True
    wrong_transaction: bool = False
    inbox: list[str] = field(default_factory=list[str])
    sent: list[str] = field(default_factory=list[str])

    def __enter__(self) -> FakeSocket:
        self.inbox = [
            json.dumps({"topic": "bridge/state", "payload": {"state": "online"}}),
            json.dumps(
                {"topic": "bridge/response/backup", "payload": {"transaction": "someone-else"}}
            ),
            json.dumps(["not", "a", "frame"]),
        ]
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def send(self, message: str) -> None:
        import base64

        self.sent.append(message)
        transaction = json.loads(message)["payload"]["transaction"]
        if not self.answer:
            return
        payload: dict[str, object] = {
            "transaction": "wrong" if self.wrong_transaction else transaction,
            "status": self.status,
        }
        if self.status == "ok":
            payload["data"] = {"zip": base64.b64encode(self.zip_bytes).decode()}
        else:
            payload["error"] = "coordinator unavailable"
        self.inbox.append(json.dumps({"topic": "bridge/response/backup", "payload": payload}))

    def recv(self, timeout: float | None = None) -> str:
        if not self.inbox:
            raise TimeoutError("no frame")
        return self.inbox.pop(0)

    def opener(self):
        return lambda _url: self


class MemoryBucket:
    """The R2 bucket in memory, with R2's conditional writes (the lock relies on them)."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.writes = 0

    def get(self, key: str) -> StoredObject | None:
        if key not in self.objects:
            return None
        return StoredObject(self.objects[key], self.etags[key])

    def put(
        self, key: str, body: bytes, *, if_match: str | None = None, if_none_match: bool = False
    ) -> str:
        if if_none_match and key in self.objects:
            raise PreconditionFailedError(key)
        if if_match is not None and self.etags.get(key) != if_match:
            raise PreconditionFailedError(key)
        self.writes += 1
        self.objects[key] = body
        self.etags[key] = f'"v{self.writes}"'
        return self.etags[key]

    def copy(self, source: str, target: str, *, source_if_match: str | None = None) -> None:
        self.put(target, self.objects[source])

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.etags.pop(key, None)

    def keys(self, prefix: str) -> list[str]:
        return sorted(k for k in self.objects if k.startswith(prefix))


class Clock:
    """Time that only moves when someone sleeps, so lock waits take no real time."""

    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.sleeps: list[float] = []
        self.on_sleep: list = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps.append(seconds)
        for hook in self.on_sleep:
            hook()


@pytest.fixture(autouse=True)
def lock_bucket(monkeypatch: pytest.MonkeyPatch) -> MemoryBucket:
    """Every session takes its R2 lock in this bucket instead of the network."""
    bucket = MemoryBucket()
    clock = Clock()
    bucket.clock = clock  # type: ignore[attr-defined]

    def make_lock(_r2: dict[str, str], owner: str) -> StateStore:
        return StateStore(
            bucket, owner, lock_wait=300, poll=15, clock=clock.time, sleep=clock.sleep
        )

    monkeypatch.setattr(session_module, "make_lock", make_lock)
    return bucket
