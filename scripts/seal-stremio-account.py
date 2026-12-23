#!/usr/bin/env python3
"""Seal the Stremio account the bootstrap logs in with (k8s/apps/media/stremio) into a SealedSecret.

  scripts/seal-stremio-account.py
  k8s/apps/media/stremio/templates/stremio-account.sealedsecret.yaml      stremio/stremio-account
      STREMIO_EMAIL STREMIO_PASSWORD      your Stremio account: stremio-bootstrap installs the addons of values.yaml in it
                                          (Torrentio, Cinemeta, subtitles). Without this Secret only the server part runs.

Values are typed at a hidden prompt (the email too), live in memory and in kubeseal's stdin only (strict scope: the sealed file
is bound to its name + namespace). Nothing is written in plaintext. This script does NOT commit.

Env: KUBESEAL_CERT (seal offline with this cert) or KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml, asks the
controller for its PUBLIC certificate).
"""

from __future__ import annotations

import getpass
import json
import os
import subprocess  # noqa: S404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "k8s/apps/media/stremio/templates/stremio-account.sealedsecret.yaml"
NAMESPACE = "stremio"
NAME = "stremio-account"


def kubeseal_args() -> list[str]:
    cert = os.environ.get("KUBESEAL_CERT")
    if cert:
        if not Path(cert).is_file():
            sys.exit(f"ERROR: KUBESEAL_CERT not readable: {cert}")
        return ["--cert", cert]
    kubeconfig = os.environ.get("KUBECONFIG_HOMELAB", str(Path.home() / ".kube/homelab-prod.yaml"))
    if not Path(kubeconfig).is_file():
        sys.exit(f"ERROR: kubeconfig not found: {kubeconfig}")
    return ["--kubeconfig", kubeconfig, "--controller-namespace", "kube-system", "--controller-name", "sealed-secrets-controller"]


def seal(email: str, password: str) -> str:
    doc = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": NAME, "namespace": NAMESPACE},
        "type": "Opaque",
        "stringData": {"STREMIO_EMAIL": email, "STREMIO_PASSWORD": password},
    }
    result = subprocess.run(  # noqa: S603
        ["kubeseal", *kubeseal_args(), "--scope", "strict", "--format", "yaml"],  # noqa: S607
        input=json.dumps(doc).encode(),
        capture_output=True,
        check=True,
    )
    return result.stdout.decode()


def main() -> int:
    email = getpass.getpass("Stremio account email: ").strip()
    password = getpass.getpass("Stremio account password: ")
    if not email or not password:
        sys.exit("ERROR: both the email and the password are needed")
    OUT.write_text(seal(email, password))
    print(f"wrote {OUT.relative_to(ROOT)} (SealedSecret, safe to commit)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
