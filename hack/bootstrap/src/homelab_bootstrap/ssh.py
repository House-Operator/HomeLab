"""SSH to the Proxmox host through a private ssh-agent, with the host key pinned.

* The private key is loaded into a throw-away agent over stdin (`ssh-add -`): it is never
  written to disk and never appears in an argv.
* The host key is never trusted on first use: the key offered by the host must match the
  fingerprint in the operator's input file, and only then does it enter a temporary
  known_hosts (`StrictHostKeyChecking=yes`).
"""

from __future__ import annotations

import contextlib
import shlex
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.inputs import Proxmox
from homelab_bootstrap.proc import Result, Runner

KEY_TYPES = "ed25519,ecdsa,rsa"
AGENT_WAIT_SECONDS = 5.0


class Shell(Protocol):
    """What the phases need from a host channel (a fake in tests)."""

    def run(
        self,
        command: str,
        *,
        input_text: str | None = ...,
        input_bytes: bytes | None = ...,
        mutating: bool = ...,
        check: bool = ...,
        timeout: float = ...,
    ) -> Result:
        """Run a shell command line on the host."""
        raise NotImplementedError

    def sh(
        self,
        *argv: str,
        input_text: str | None = ...,
        mutating: bool = ...,
        check: bool = ...,
    ) -> Result:
        """Run an argv on the host, quoted."""
        raise NotImplementedError


@dataclass(frozen=True)
class Remote:
    """A command channel to a host. Tests substitute a fake with the same two methods."""

    runner: Runner
    user: str
    host: str
    port: int
    known_hosts: Path
    agent_socket: Path

    def run(
        self,
        command: str,
        *,
        input_text: str | None = None,
        input_bytes: bytes | None = None,
        mutating: bool = False,
        check: bool = True,
        timeout: float = 900,
    ) -> Result:
        return self.runner.run(
            "ssh",
            *self._options(),
            f"{self.user}@{self.host}",
            command,
            input_text=input_text,
            input_bytes=input_bytes,
            env={"SSH_AUTH_SOCK": str(self.agent_socket)},
            mutating=mutating,
            check=check,
            timeout=timeout,
        )

    def sh(
        self,
        *argv: str,
        input_text: str | None = None,
        mutating: bool = False,
        check: bool = True,
    ) -> Result:
        """Run an argv on the remote host with proper quoting."""
        return self.run(shlex.join(argv), input_text=input_text, mutating=mutating, check=check)

    def _options(self) -> list[str]:
        return [
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={self.known_hosts}",
            "-o", f"IdentityAgent={self.agent_socket}",
            "-o", "ConnectTimeout=15",
            "-p", str(self.port),
        ]  # fmt: skip


def host_key_line(runner: Runner, proxmox: Proxmox) -> str:
    """Return the known_hosts line whose fingerprint equals the pinned one, else fail."""
    scan = runner.run(
        "ssh-keyscan", "-p", str(proxmox.ssh_port), "-t", KEY_TYPES, proxmox.host, check=False
    )
    seen: list[str] = []
    for line in (ln for ln in scan.stdout.splitlines() if ln and not ln.startswith("#")):
        fingerprint = runner.run("ssh-keygen", "-l", "-f", "-", input_text=line + "\n", check=False)
        parts = fingerprint.stdout.split()
        if len(parts) >= 2:  # noqa: PLR2004 - "<bits> <fingerprint> <comment> (<type>)"
            seen.append(parts[1])
            if parts[1] == proxmox.ssh_host_fingerprint:
                return line
    if not seen:
        raise ConfigurationError("could not read an SSH host key from the Proxmox host")
    raise ConfigurationError(
        "the Proxmox host's SSH key does not match 'proxmox.ssh_host_fingerprint' "
        f"(host offers: {', '.join(sorted(set(seen)))}). Refusing to connect."
    )


@contextmanager
def connect(runner: Runner, proxmox: Proxmox, workdir: Path) -> Generator[Remote]:
    """Start a private agent, load the key, verify and pin the host key, yield a Remote."""
    socket = workdir / "agent.sock"
    socket.unlink(missing_ok=True)
    known_hosts = workdir / "known_hosts"
    line = host_key_line(runner, proxmox)
    known_hosts.write_text(line + "\n")
    known_hosts.chmod(0o600)
    agent = runner.popen("ssh-agent", "-D", "-a", str(socket))
    try:
        deadline = time.monotonic() + AGENT_WAIT_SECONDS
        while not socket.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not socket.exists():
            raise ConfigurationError("the private ssh-agent did not start")
        runner.run(
            "ssh-add",
            "-",
            input_text=proxmox.ssh_private_key.get_secret_value().strip() + "\n",
            env={"SSH_AUTH_SOCK": str(socket)},
        )
        yield Remote(runner, proxmox.ssh_user, proxmox.host, proxmox.ssh_port, known_hosts, socket)
    finally:
        agent.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            agent.wait(timeout=5)
        socket.unlink(missing_ok=True)
        known_hosts.unlink(missing_ok=True)
