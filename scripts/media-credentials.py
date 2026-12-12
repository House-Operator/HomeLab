#!/usr/bin/env python3
"""Seal the accounts YOU own for the media stack (k8s/apps/media/media-stack) into ONE SealedSecret.

  k8s/apps/media/media-stack/templates/media-credentials.sealedsecret.yaml      media-stack/media-credentials
      P2PBG_USERNAME P2PBG_PASSWORD               p2pbg.com (private tracker, added to Prowlarr by arr-bootstrap)
      OPENSUBTITLES_USERNAME OPENSUBTITLES_PASSWORD   opensubtitles.com (optional extra Bazarr provider)

Every account is optional: leave the username empty to skip it (arr-bootstrap then skips that indexer/provider and
logs it). The chart references the Secret with `optional: true`, so the stack also runs without the file.
The Secret is replaced as a whole: to add an account later, run this again and enter ALL the accounts you want.

Values are typed at a hidden prompt, live in memory and in kubeseal's stdin only (strict scope: the sealed file is bound
to its name + namespace). Nothing is written in plaintext. This script does NOT commit.

Env: KUBESEAL_CERT (seal offline with this cert) or KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml, asks the
controller for its PUBLIC certificate).
"""

from __future__ import annotations

import getpass
import json
import os
import subprocess  # noqa: S404
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "k8s/apps/media/media-stack/templates/media-credentials.sealedsecret.yaml"
NAMESPACE = "media-stack"
NAME = "media-credentials"
# (label shown at the prompt, username key, password key)
ACCOUNTS = (
    ("p2pbg.com", "P2PBG_USERNAME", "P2PBG_PASSWORD"),
    ("opensubtitles.com", "OPENSUBTITLES_USERNAME", "OPENSUBTITLES_PASSWORD"),
)

Sealer = Callable[[dict[str, object]], str]


def secret_doc(values: dict[str, str]) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": NAME, "namespace": NAMESPACE},
        "type": "Opaque",
        "stringData": values,
    }


def kubeseal_args() -> list[str]:
    cert = os.environ.get("KUBESEAL_CERT")
    if cert:
        if not Path(cert).is_file():
            sys.exit(f"ERROR: KUBESEAL_CERT not readable: {cert}")
        return ["--cert", cert]
    kubeconfig = os.environ.get("KUBECONFIG_HOMELAB", str(Path.home() / ".kube/homelab-prod.yaml"))
    if not Path(kubeconfig).is_file():
        sys.exit(f"ERROR: kubeconfig not found: {kubeconfig}")
    return [
        "--kubeconfig",
        kubeconfig,
        "--controller-namespace",
        "kube-system",
        "--controller-name",
        "sealed-secrets-controller",
    ]


def kubeseal(doc: dict[str, object]) -> str:
    """Seal one Secret (strict scope) over stdin; the plaintext never reaches argv or disk."""
    result = subprocess.run(  # noqa: S603
        ["kubeseal", *kubeseal_args(), "--scope", "strict", "--format", "yaml"],  # noqa: S607
        input=json.dumps(doc).encode(),
        capture_output=True,
        check=True,
    )
    return result.stdout.decode()


def build(accounts: dict[str, tuple[str, str]], *, seal: Sealer = kubeseal, out: Path = OUT) -> dict[Path, str]:
    """`accounts`: label -> (username, password); accounts with an empty username are skipped. Returns {file: sealed YAML}."""
    values: dict[str, str] = {}
    for label, user_key, password_key in ACCOUNTS:
        username, password = accounts.get(label, ("", ""))
        if not username:
            continue
        if not password:
            sys.exit(f"ERROR: {label}: a username needs a password")
        values[user_key], values[password_key] = username, password
    if not values:
        sys.exit("ERROR: no account given, nothing to seal")
    return {out: seal(secret_doc(values))}


def main() -> int:
    if subprocess.run(["which", "kubeseal"], capture_output=True, check=False).returncode:  # noqa: S603,S607
        sys.exit("ERROR: 'kubeseal' not found in PATH")
    accounts: dict[str, tuple[str, str]] = {}
    for label, *_ in ACCOUNTS:
        username = input(f"{label} username (empty = skip): ").strip()
        accounts[label] = (username, getpass.getpass(f"{label} password: ") if username else "")
    for path, text in build(accounts).items():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        tmp.replace(path)
        print(f"sealed -> {path.relative_to(ROOT)}")
    print("\nNEXT: commit the file (signed) and push; arr-bootstrap adds the indexer/provider on its next run (<= 10 min).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
