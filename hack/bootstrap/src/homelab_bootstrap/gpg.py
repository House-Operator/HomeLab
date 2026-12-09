"""Encrypt/decrypt the operator's input file with symmetric GPG (AES256).

The passphrase travels over an inherited pipe (never argv/env); plaintext exists only in
memory (decrypt writes to stdout, encrypt reads stdin) — no plaintext file is ever written.
"""

from __future__ import annotations

from pathlib import Path

from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.proc import Runner

COMMON = (
    "--batch", "--quiet", "--no-tty", "--pinentry-mode", "loopback", "--passphrase-fd", "{fd:pass}",
)  # fmt: skip


def decrypt(runner: Runner, path: Path, passphrase: str) -> str:
    if not path.is_file():
        raise ConfigurationError(f"input file not found: {path}")
    result = runner.run(
        "gpg", *COMMON, "--decrypt", str(path), fds={"pass": passphrase.encode()}, check=False
    )
    if not result.ok or not result.stdout:
        raise ConfigurationError("could not decrypt the input file (wrong passphrase / not GPG)")
    return result.stdout


def encrypt(runner: Runner, plaintext: str, out: Path, passphrase: str) -> None:
    if out.exists():
        raise ConfigurationError(f"refusing to overwrite {out}")
    runner.run(
        "gpg", *COMMON, "--symmetric", "--cipher-algo", "AES256", "--output", str(out),
        input_text=plaintext, fds={"pass": passphrase.encode()}, mutating=True,
    )  # fmt: skip
    out.chmod(0o600)
