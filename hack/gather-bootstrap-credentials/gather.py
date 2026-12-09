#!/usr/bin/env python3
"""TEMPORARY: gather the bootstrap tool's input credentials from the LIVE cluster.

Reads every credential `homelab-bootstrap` needs (see hack/bootstrap/README.md) from the running
cluster and writes them straight into a GPG-encrypted input file. Nothing is printed, no plaintext
file is ever written, and secrets never appear on a command line.

Sources (read-only):
  * Vault KV `house-operator/*` — read through `kubectl exec` into vault-0, authenticated with the
    root token from the `vault-init` Secret (token passed on stdin, never argv)
  * `argocd/repo-homelab` — fallback for the GitHub App credentials if Vault is unreachable

Not in the cluster, so supplied by flag/prompt: the gh-runner's network settings and the pinned
Proxmox SSH host-key fingerprint (taken from your ~/.ssh/known_hosts, never from the network).

Delete this directory once the encrypted file is stored offline.
"""

# ruff: noqa: T201 - an operator-facing CLI: it talks to the terminal (never with secret values)
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import importlib
import ipaddress
import json
import os
import re
import resource
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

VAULT_NAMESPACE = "vault"
VAULT_POD = "vault-0"
VAULT_ADDR = "http://vault-active.vault:8200"  # as backup-cluster.yaml does: reaches the leader
KV_MOUNT = "house-operator"
MIN_PASSPHRASE = 16
SYNCED_FOLDERS = (
    "onedrive",
    "cloudstorage",
    "dropbox",
    "icloud",
    "google drive",
    "mobile documents",
)
ENV_ALLOWLIST = (
    "PATH", "HOME", "USER", "LANG", "LC_ALL", "TERM", "TMPDIR", "KUBECONFIG",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
)  # fmt: skip
PEM = re.compile(r"\A-----BEGIN ([A-Z0-9 ]+)-----\s[\s\S]+\s-----END \1-----\s*\Z")
FINGERPRINT = re.compile(r"\ASHA256:[A-Za-z0-9+/]{43}\Z")
TOKEN = re.compile(r"\A[^@\s]+@[^!\s]+![^=\s]+=[0-9a-f-]{36}\Z")


class GatherError(Exception):
    """An expected failure; reported as one scrubbed line, never with a traceback."""


class Redactor:
    """Masks every secret that has been read, in any text this script prints."""

    def __init__(self) -> None:
        self._values: set[str] = set()

    def register(self, *values: str) -> None:
        for value in values:
            for candidate in (value, *value.splitlines()):
                if len(candidate.strip()) >= 4:  # noqa: PLR2004
                    self._values.add(candidate.strip())

    def scrub(self, text: str) -> str:
        for value in sorted(self._values, key=len, reverse=True):
            text = text.replace(value, "********")
        return text


REDACT = Redactor()


# ── running kubectl / gpg without ever putting a secret in argv ──────────────────────


def child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ENV_ALLOWLIST}
    default = Path.home() / ".kube" / "homelab-prod.yaml"
    if "KUBECONFIG" not in env and default.is_file():
        env["KUBECONFIG"] = str(default)  # same default as scripts/dr-bundle.sh
    return env


def run(
    argv: Sequence[str],
    *,
    stdin: str | None = None,
    pass_fds: Sequence[int] = (),
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    executable = shutil.which(argv[0], path=child_env().get("PATH"))
    if executable is None:
        raise GatherError(f"required tool not found on PATH: {argv[0]}")
    try:
        done = subprocess.run(  # noqa: S603 - argv list, no shell, absolute executable
            [executable, *argv[1:]],
            input=stdin,
            capture_output=True,
            text=True,
            env=child_env(),
            pass_fds=tuple(pass_fds),
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GatherError(f"timed out: {argv[0]}") from None
    if check and done.returncode != 0:
        tail = "\n".join(done.stderr.strip().splitlines()[-5:])
        raise GatherError(REDACT.scrub(f"{argv[0]} failed (exit {done.returncode}): {tail}"))
    return done


def kubectl(
    *args: str, stdin: str | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return run(["kubectl", *args], stdin=stdin, check=check)


# ── reading the cluster ───────────────────────────────────────────────────────────────


def secret_data(namespace: str, name: str) -> dict[str, str] | None:
    done = kubectl("-n", namespace, "get", "secret", name, "-o", "json", check=False)
    if done.returncode != 0:
        return None
    document = cast(dict[str, object], json.loads(done.stdout))
    raw = cast(dict[str, object], document.get("data") or {})
    data = {k: base64.b64decode(str(v)).decode() for k, v in raw.items()}
    REDACT.register(*data.values())
    return data


def vault_root_token() -> str | None:
    data = secret_data(VAULT_NAMESPACE, "vault-init")
    token = (data or {}).get("root-token", "").strip()
    return token or None


def vault_kv(token: str, path: str) -> dict[str, str] | None:
    """KV v2 entry as {field: value}; the token travels on stdin, the path is a fixed constant."""
    script = (
        f"export VAULT_ADDR={VAULT_ADDR}; read -r VAULT_TOKEN; export VAULT_TOKEN; "
        f"vault kv get -mount={KV_MOUNT} -format=json {path}"
    )
    done = kubectl(
        "-n", VAULT_NAMESPACE, "exec", "-i", VAULT_POD, "--", "sh", "-c", script,
        stdin=token + "\n", check=False,
    )  # fmt: skip
    if done.returncode != 0:
        return None
    outer = cast(dict[str, object], json.loads(done.stdout))
    inner = cast(dict[str, object], cast(dict[str, object], outer.get("data", {})).get("data", {}))
    entry = {k: str(v) for k, v in inner.items()}
    REDACT.register(*entry.values())
    return entry


@dataclass(frozen=True)
class Found:
    value: str
    source: str


def collect() -> tuple[dict[str, Found], list[str]]:
    """Every credential the cluster can provide, keyed by its input-file path."""
    found: dict[str, Found] = {}
    notes: list[str] = []
    token = vault_root_token()
    kv: dict[str, dict[str, str]] = {}
    if token is None:
        notes.append("Vault root token (secret vault/vault-init) is not readable")
    else:
        REDACT.register(token)
        for path in ("proxmox/hp", "tofu", "r2", "restic", "github-app"):
            entry = vault_kv(token, path)
            if entry is None:
                notes.append(f"Vault KV {KV_MOUNT}/{path} is not readable")
            else:
                kv[path] = entry

    def take(target: str, path: str, field: str) -> None:
        value = kv.get(path, {}).get(field, "").strip()
        if value:
            found[target] = Found(value, f"vault:{KV_MOUNT}/{path}#{field}")

    take("proxmox.host", "proxmox/hp", "host")
    take("proxmox.ssh_private_key", "proxmox/hp", "ssh_private_key")
    take("proxmox.api_token", "proxmox/hp", "provider_api_token")
    take("tofu.state_passphrase", "tofu", "state_passphrase")
    for field in ("s3_api", "bucket", "access_key_id", "secret_access_key"):
        take(f"r2.{field}", "r2", field)
    take("restic.password", "restic", "password")
    for field in ("app_id", "installation_id", "private_key"):
        take(f"github.app.{field}", "github-app", field)

    if not all(f"github.app.{f}" in found for f in ("app_id", "installation_id", "private_key")):
        repo = secret_data("argocd", "repo-homelab") or {}
        for target, key in (
            ("github.app.app_id", "githubAppID"),
            ("github.app.installation_id", "githubAppInstallationID"),
            ("github.app.private_key", "githubAppPrivateKey"),
        ):
            if target not in found and repo.get(key, "").strip():
                found[target] = Found(repo[key].strip(), f"secret:argocd/repo-homelab#{key}")
    return found, notes


# ── what the cluster cannot tell us ───────────────────────────────────────────────────


def host_of(value: str) -> str:
    """The KV `host` may be a bare host or a URL; the input file wants the bare host."""
    parsed = urlparse(value if "//" in value else f"//{value}")
    return parsed.hostname or value


def known_hosts_fingerprint(host: str) -> str | None:
    """The pinned fingerprint comes from the operator's own known_hosts, never from the wire."""
    known = Path.home() / ".ssh" / "known_hosts"
    if not known.is_file():
        return None
    lookup = run(["ssh-keygen", "-F", host, "-f", str(known)], check=False)
    lines = [ln for ln in lookup.stdout.splitlines() if ln and not ln.startswith("#")]
    fingerprints: dict[str, str] = {}
    for line in lines:
        parts = run(["ssh-keygen", "-l", "-f", "-"], stdin=line + "\n", check=False).stdout.split()
        if len(parts) >= 4:  # noqa: PLR2004 - "<bits> <fingerprint> <host> (<TYPE>)"
            fingerprints[parts[-1].strip("()")] = parts[1]
    for kind in ("ED25519", "ECDSA", "RSA"):
        if kind in fingerprints:
            return fingerprints[kind]
    return next(iter(fingerprints.values()), None)


def ask(prompt: str, supplied: str | None, *, interactive: bool, hidden: bool = False) -> str:
    if supplied:
        return supplied
    if not interactive:
        raise GatherError(f"{prompt} was not given and there is no terminal to ask on")
    answer = getpass.getpass(f"{prompt}: ") if hidden else input(f"{prompt}: ")
    return answer.strip()


def runner_settings(args: argparse.Namespace, *, interactive: bool) -> dict[str, object]:
    vmid = ask("gh-runner LXC VMID", args.runner_vmid, interactive=interactive)
    ip = ask(
        "gh-runner address in CIDR form (e.g. 10.10.6.30/24)",
        args.runner_ip,
        interactive=interactive,
    )
    gateway = ask("gh-runner gateway", args.runner_gateway, interactive=interactive)
    dns = ask("gh-runner DNS servers (comma separated)", args.runner_dns, interactive=interactive)
    template = ask(
        "LXC template (storage:vztmpl/<file>)", args.runner_template, interactive=interactive
    )
    try:
        ipaddress.ip_interface(ip)
        ipaddress.IPv4Address(gateway)
        servers = [s.strip() for s in dns.split(",") if s.strip()]
        for server in servers:
            ipaddress.IPv4Address(server)
        number = int(vmid)
    except ValueError:
        raise GatherError("runner settings: vmid, ip (CIDR), gateway or dns is malformed") from None
    if "/" not in ip or not servers:
        raise GatherError("runner settings: ip must be CIDR and at least one DNS server is needed")
    settings: dict[str, object] = {
        "vmid": number, "ip": ip, "gateway": gateway, "dns": servers, "template": template,
    }  # fmt: skip
    if args.runner_hostname:
        settings["hostname"] = args.runner_hostname
    return settings


# ── assembling, checking and encrypting ───────────────────────────────────────────────

REQUIRED = (
    "proxmox.host", "proxmox.ssh_private_key", "tofu.state_passphrase",
    "r2.s3_api", "r2.bucket", "r2.access_key_id", "r2.secret_access_key",
    "restic.password", "github.app.app_id", "github.app.installation_id", "github.app.private_key",
)  # fmt: skip


def warnings_for(values: Mapping[str, str]) -> list[str]:
    """Field names only. These are values the bootstrap tool's validator would reject."""
    checks: list[tuple[str, Callable[[str], bool], str]] = [
        ("proxmox.ssh_private_key", lambda v: bool(PEM.match(v)), "is not a PEM block"),
        ("github.app.private_key", lambda v: bool(PEM.match(v)), "is not a PEM block"),
        ("proxmox.api_token", lambda v: bool(TOKEN.match(v)), "is not user@realm!id=<uuid>"),
        ("r2.s3_api", lambda v: v.startswith("https://"), "is not an https:// URL"),
        (
            "tofu.state_passphrase",
            lambda v: len(v) >= MIN_PASSPHRASE,
            "is shorter than 16 characters",
        ),
        ("restic.password", lambda v: len(v) >= MIN_PASSPHRASE, "is shorter than 16 characters"),
        ("github.app.app_id", str.isdigit, "is not numeric"),
        ("github.app.installation_id", str.isdigit, "is not numeric"),
    ]
    return [f"{name} {why}" for name, ok, why in checks if name in values and not ok(values[name])]


def scalar(value: object) -> str:
    """JSON string/number syntax is valid YAML (a PEM becomes one double-quoted line with \\n)."""
    return json.dumps(value, ensure_ascii=False)


def to_yaml(node: Mapping[str, object], indent: int = 0) -> str:
    pad = "  " * indent
    lines: list[str] = []
    for key, value in node.items():
        if isinstance(value, Mapping):
            lines.append(f"{pad}{key}:")
            lines.append(to_yaml(cast(Mapping[str, object], value), indent + 1))
        else:
            lines.append(f"{pad}{key}: {scalar(value)}")
    return "\n".join(lines)


def nest(flat: Mapping[str, object]) -> dict[str, object]:
    document: dict[str, object] = {}
    for dotted, value in flat.items():
        *parents, leaf = dotted.split(".")
        node = document
        for key in parents:
            node = cast(dict[str, object], node.setdefault(key, {}))
        node[leaf] = value
    return document


def check_destination(path: Path) -> None:
    resolved = path.expanduser().resolve()
    if any(marker in str(resolved).lower() for marker in SYNCED_FOLDERS):
        raise GatherError("refusing to write under a cloud-synced folder; choose a local path")
    if resolved.exists():
        raise GatherError(f"{resolved} already exists; refusing to overwrite")
    if not resolved.parent.is_dir():
        raise GatherError(f"directory does not exist: {resolved.parent}")


def read_passphrase(*, interactive: bool) -> str:
    if not interactive:
        raise GatherError("a terminal is needed to choose the file passphrase")
    first = getpass.getpass("Passphrase for the encrypted file (>=16 chars): ")
    if len(first) < MIN_PASSPHRASE or first != getpass.getpass("Repeat it: "):
        raise GatherError("the passphrases differ or are shorter than 16 characters")
    REDACT.register(first)
    return first


GPG_FLAGS = ("--batch", "--quiet", "--no-tty", "--pinentry-mode", "loopback")


def gpg_with_passphrase(args: Sequence[str], passphrase: str, stdin: str | None) -> str:
    """Run gpg with the passphrase on an inherited pipe (never argv or env)."""
    read_end, write_end = os.pipe()
    os.set_inheritable(read_end, True)
    try:
        os.write(write_end, passphrase.encode())
        os.close(write_end)
        done = run(
            ["gpg", *GPG_FLAGS, "--passphrase-fd", str(read_end), *args],
            stdin=stdin, pass_fds=[read_end], check=False,
        )  # fmt: skip
    finally:
        os.close(read_end)
    if done.returncode != 0:
        raise GatherError("gpg failed (wrong passphrase, or gpg is not set up)")
    return done.stdout


def encrypt_and_verify(plaintext: str, output: Path, passphrase: str) -> str:
    gpg_with_passphrase(
        ["--symmetric", "--cipher-algo", "AES256", "--output", str(output)], passphrase, plaintext
    )
    output.chmod(0o600)
    again = gpg_with_passphrase(["--decrypt", str(output)], passphrase, None)
    if hashlib.sha256(again.encode()).digest() != hashlib.sha256(plaintext.encode()).digest():
        output.unlink(missing_ok=True)
        raise GatherError("round-trip check of the encrypted file failed; it was removed")
    return again


def validate_with_bootstrap_tool(plaintext: str) -> str:
    try:  # optional: only if the bootstrap tool is importable from this environment
        parse = cast(
            Callable[[str], object], importlib.import_module("homelab_bootstrap.inputs").parse
        )
    except (ImportError, AttributeError):
        return "not checked (homelab-bootstrap is not installed here); run `secrets validate` on it"
    try:
        parse(plaintext)
    except Exception as error:
        return f"REJECTED by the bootstrap tool's validator:\n{error}"
    return "accepted by the bootstrap tool's validator"


# ── main ──────────────────────────────────────────────────────────────────────────────


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "-o", "--output", type=Path, help="encrypted output file (e.g. ~/dr/secrets.yaml.gpg)"
    )
    p.add_argument(
        "--check", action="store_true", help="only report what is found (names, never values)"
    )
    p.add_argument("--yes", action="store_true", help="do not ask to confirm the kube context")
    p.add_argument("--ssh-host-fingerprint", help="SHA256:... of the Proxmox SSH host key")
    p.add_argument("--runner-vmid")
    p.add_argument("--runner-ip", help="CIDR, e.g. 10.10.6.30/24")
    p.add_argument("--runner-gateway")
    p.add_argument("--runner-dns", help="comma separated")
    p.add_argument("--runner-template", help="storage:vztmpl/<file>")
    p.add_argument("--runner-hostname")
    return p


def confirm_cluster(*, assume_yes: bool, interactive: bool) -> None:
    context = kubectl("config", "current-context").stdout.strip()
    print(f"kube context: {context}")
    if assume_yes:
        return
    if not interactive or input(
        "Read credentials from this cluster? [y/N] "
    ).strip().lower() not in {"y", "yes"}:
        raise GatherError("not confirmed")


def execute(args: argparse.Namespace) -> int:
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not args.check:
        if args.output is None:
            raise GatherError("give -o/--output (or use --check)")
        check_destination(args.output)
    confirm_cluster(assume_yes=args.yes, interactive=interactive)

    found, notes = collect()
    for note in notes:
        print(f"note: {note}")
    missing = [name for name in REQUIRED if name not in found]
    print("\nfound in the cluster:")
    for name in (*REQUIRED, "proxmox.api_token"):
        status = f"{found[name].source}" if name in found else "MISSING"
        print(f"  {name:<32} {status}")
    if "proxmox.api_token" not in found:
        print("  (no Proxmox API token in Vault: the tool will create one on an empty host)")
    if missing:
        raise GatherError(f"missing in the cluster: {', '.join(missing)}")

    values = {name: item.value for name, item in found.items()}
    values["proxmox.host"] = host_of(values["proxmox.host"])
    warnings = warnings_for(values)
    for warning in warnings:
        print(f"warning: {warning}")
    if args.check:
        print("\n--check: nothing written")
        return 0

    fingerprint = args.ssh_host_fingerprint or known_hosts_fingerprint(values["proxmox.host"])
    if not fingerprint or not FINGERPRINT.match(fingerprint):
        raise GatherError(
            "no pinned SSH host-key fingerprint: it is not in your ~/.ssh/known_hosts. "
            "Verify it on the Proxmox console (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`) "
            "and pass --ssh-host-fingerprint SHA256:..."
        )
    print(f"proxmox.ssh_host_fingerprint     {fingerprint}")
    runner = runner_settings(args, interactive=interactive)

    flat: dict[str, object] = {**values, "proxmox.ssh_host_fingerprint": fingerprint}
    document = nest(flat)
    document["runner"] = runner
    plaintext = to_yaml(document) + "\n"
    REDACT.register(*values.values())

    passphrase = read_passphrase(interactive=interactive)
    output = args.output.expanduser().resolve()
    decrypted = encrypt_and_verify(plaintext, output, passphrase)
    print(f"\nwrote {output} (encrypted, mode 600)")
    print(f"validation: {validate_with_bootstrap_tool(decrypted)}")
    print(
        "\nNext: move it to OFFLINE storage, then delete this directory "
        "(hack/gather-bootstrap-credentials) in a PR."
    )
    return 0


def main() -> int:
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # no core dumps holding secrets
    args = parser().parse_args()
    try:
        return execute(args)
    except GatherError as error:
        print(f"error: {REDACT.scrub(str(error))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as error:
        print(f"unexpected {type(error).__name__}: {REDACT.scrub(str(error))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
