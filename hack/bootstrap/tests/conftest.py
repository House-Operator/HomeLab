# pyright: basic
"""Fakes: a recording runner and a Proxmox-shaped shell, plus a fully valid input fixture."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from homelab_bootstrap import r2
from homelab_bootstrap.context import Context
from homelab_bootstrap.guided import Guide
from homelab_bootstrap.inputs import Inputs, parse
from homelab_bootstrap.proc import Call, Result, Runner
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.state_store import (
    PreconditionFailedError,
    StateError,
    StateStore,
    StoredObject,
)


def pem(kind: str, body: str) -> str:
    """Built at runtime so no literal private-key block sits in the repo (secret scanners)."""
    dashes = "-" * 5
    return f"{dashes}BEGIN {kind}{dashes}\n{body}\n{dashes}END {kind}{dashes}\n"


PEM_SSH = pem("OPENSSH PRIVATE KEY", "c3NoLWZha2Uta2V5LW1hdGVyaWFs")
PEM_APP = pem("RSA PRIVATE KEY", "ZmFrZS1naXRodWItYXBwLWtleQ==")
SECRETS = {
    "r2_key": "R2KEYID-aaaa1111",
    "r2_secret": "R2SECRET-bbbb2222-cccc",
    "restic": "RESTIC-PASSWORD-1234567890",
    "tofu": "TOFU-STATE-PASSPHRASE-123456",
    "token": "tofu@pve!provider=11111111-2222-3333-4444-555555555555",
}
FINGERPRINT = "SHA256:" + "A" * 43

INPUT_YAML = f"""
proxmox:
  host: 10.10.6.5
  ssh_private_key: |
{"".join("    " + line + chr(10) for line in PEM_SSH.splitlines())}
  ssh_host_fingerprint: {FINGERPRINT}
tofu:
  state_passphrase: {SECRETS["tofu"]}
r2:
  s3_api: https://example.r2.cloudflarestorage.com
  bucket: homelab-backups
  access_key_id: {SECRETS["r2_key"]}
  secret_access_key: {SECRETS["r2_secret"]}
restic:
  password: {SECRETS["restic"]}
github:
  app:
    app_id: "12345"
    installation_id: "67890"
    private_key: |
{"".join("      " + line + chr(10) for line in PEM_APP.splitlines())}
runner:
  vmid: 910
  nics:
    - {{vlan: 4, ip: dhcp, firewall: true}}
    - {{ip: dhcp}}
  template: local:vztmpl/debian-13-standard_13.6-1_amd64.tar.zst
"""

Handler = Callable[[str, Sequence[str], str | None, Mapping[str, str]], Result]


@dataclass
class FakeRunner(Runner):
    """Records calls like the real runner, answers them from a handler."""

    handler: Handler = field(default=lambda *_: Result(0, "", ""))
    seen_env: list[Mapping[str, str]] = field(default_factory=list[Mapping[str, str]])
    seen_stdin: list[str | None] = field(default_factory=list[str | None])
    byte_calls: list[tuple[str, tuple[str, ...], bytes | None]] = field(
        default_factory=list[tuple[str, tuple[str, ...], bytes | None]]
    )
    seen_fds: list[Mapping[str, bytes]] = field(default_factory=list[Mapping[str, bytes]])
    piped: list[tuple[Sequence[str], Sequence[str]]] = field(
        default_factory=list[tuple[Sequence[str], Sequence[str]]]
    )

    def which(self, tool: str) -> str | None:
        return f"/fake/{tool}"

    def pipe(  # type: ignore[override]
        self,
        producer: Sequence[str],
        consumer: Sequence[str],
        *,
        producer_env: Mapping[str, str] | None = None,
        consumer_env: Mapping[str, str] | None = None,
        timeout: float = 0,
        mutating: bool = True,
    ) -> None:
        del producer_env, consumer_env, timeout
        self.calls.append(Call(consumer[0], tuple(consumer[1:]), mutating))
        if not (mutating and self.plan_only):
            self.piped.append((producer, consumer))

    def run(  # type: ignore[override]
        self,
        tool: str,
        *args: str,
        input_text: str | None = None,
        input_bytes: bytes | None = None,
        fds: Mapping[str, bytes] | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = 0,
        check: bool = True,
        mutating: bool = False,
    ) -> Result:
        del cwd, timeout
        self.byte_calls.append((tool, args, input_bytes))
        self.seen_fds.append(dict(fds or {}))
        self.calls.append(Call(tool, args, mutating))
        self.seen_env.append(dict(env or {}))
        self.seen_stdin.append(input_text)
        if mutating and self.plan_only:
            return Result(0, "", "")
        result = self.handler(tool, args, input_text, env or {})
        if check and not result.ok:
            raise AssertionError(f"unexpected failure: {tool} {args}: {result.stderr}")
        return result


@dataclass
class FakeShell:
    """A Proxmox host: handler decides the answer; mutating calls are recorded."""

    handler: Callable[[str, str | None], Result]
    calls: list[Call] = field(default_factory=list[Call])
    plan_only: bool = False

    def run(
        self,
        command: str,
        *,
        input_text: str | None = None,
        input_bytes: bytes | None = None,
        mutating: bool = False,
        check: bool = True,
        timeout: float = 0,
    ) -> Result:
        del input_bytes, timeout
        self.calls.append(Call("remote", (command,), mutating))
        if mutating and self.plan_only:
            return Result(0, "", "")
        result = self.handler(command, input_text)
        if check and not result.ok:
            raise AssertionError(f"unexpected failure: {command}")
        return result

    def sh(
        self,
        *argv: str,
        input_text: str | None = None,
        mutating: bool = False,
        check: bool = True,
    ) -> Result:
        import shlex

        return self.run(shlex.join(argv), input_text=input_text, mutating=mutating, check=check)

    def mutating(self) -> list[Call]:
        return [c for c in self.calls if c.mutating]


class MemoryStore:
    """An S3 bucket in memory with the conditional-write rules R2 documents (412 on mismatch)."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.versions = 0
        self.etags: dict[str, str] = {}
        self.unreachable = False
        self.on_write: list[Callable[[str], None]] = []  # hooks: run just before a write lands

    def _check(self) -> None:
        if self.unreachable:
            raise StateError("R2 read failed: unreachable")

    def _etag(self, key: str) -> str | None:
        return self.etags.get(key)

    def _store(self, key: str, body: bytes) -> str:
        self.versions += 1
        self.objects[key] = body
        self.etags[key] = f'"v{self.versions}"'
        return self.etags[key]

    def get(self, key: str) -> StoredObject | None:
        self._check()
        return StoredObject(self.objects[key], self.etags[key]) if key in self.objects else None

    def put(
        self, key: str, body: bytes, *, if_match: str | None = None, if_none_match: bool = False
    ) -> str:
        self._check()
        for hook in self.on_write:
            hook(key)
        if if_none_match and key in self.objects:
            raise PreconditionFailedError(key)
        if if_match is not None and self._etag(key) != if_match:
            raise PreconditionFailedError(key)
        return self._store(key, body)

    def copy(self, source: str, target: str, *, source_if_match: str | None = None) -> None:
        self._check()
        if source not in self.objects:
            raise StateError(f"R2 copy {source} failed: NoSuchKey")
        if source_if_match is not None and self._etag(source) != source_if_match:
            raise PreconditionFailedError(source)
        self._store(target, self.objects[source])

    def delete(self, key: str) -> None:
        self._check()
        self.objects.pop(key, None)
        self.etags.pop(key, None)

    def keys(self, prefix: str) -> list[str]:
        self._check()
        return sorted(k for k in self.objects if k.startswith(prefix))


@pytest.fixture(autouse=True)
def r2_bucket(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    """Every `r2.state_store` of the test talks to this bucket instead of the network."""
    bucket = MemoryStore()
    monkeypatch.setattr(
        r2, "state_store", lambda _inputs, owner: StateStore(bucket, owner, poll=0, lock_wait=0)
    )
    return bucket


@pytest.fixture(autouse=True)
def _clean_redactor() -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    REDACTOR.clear()
    yield
    REDACTOR.clear()


@pytest.fixture
def inputs() -> Inputs:
    return parse(INPUT_YAML)


@pytest.fixture
def make_context(tmp_path: Path, inputs: Inputs):
    def build(
        shell: FakeShell,
        runner: FakeRunner | None = None,
        *,
        interactive: bool = True,
        answers: Collection[str] = (),
        destructive: frozenset[str] = frozenset(),
        plan: bool = False,
    ) -> Context:
        queue = list(answers)
        guide = Guide(
            interactive=interactive,
            plan_only=plan,
            ask=lambda _prompt: queue.pop(0) if queue else "y",
        )
        run = runner or FakeRunner(environ={})
        run.plan_only = plan
        shell.plan_only = plan
        workdir = tmp_path / "work"
        workdir.mkdir(mode=0o700, exist_ok=True)
        repo = Path(__file__).resolve().parents[3]
        return Context(inputs, run, shell, guide, workdir, repo, allow_destructive=destructive)

    return build


def assert_no_secret_in_argv(*recorders: FakeRunner | FakeShell) -> None:
    """No fixture secret may appear in any recorded command line."""
    for recorder in recorders:
        for call in recorder.calls:
            line = " ".join((call.tool, *call.args))
            for name, value in SECRETS.items():
                assert value not in line, f"{name} leaked into: {line[:80]}"
            assert PEM_SSH.splitlines()[1] not in line
            assert PEM_APP.splitlines()[1] not in line


@pytest.fixture(autouse=True)
def _on_current_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real check inspects the developer's own checkout; test_checkout.py covers it."""
    from homelab_bootstrap import cli

    monkeypatch.setattr(cli, "ensure_latest_main", lambda *_a, **_k: None)
