#!/usr/bin/env python3
"""Generate and seal the random secrets of the media stack (k8s/apps/media/media-stack) in ONE run.

  k8s/apps/media/media-stack/templates/arr-api-keys.sealedsecret.yaml      media-stack/arr-api-keys
      SONARR_API_KEY RADARR_API_KEY PROWLARR_API_KEY BAZARR_API_KEY SABNZBD_API_KEY
      (each app reads its own key from `<APP>__AUTH__APIKEY`; Prowlarr, Seerr, Bazarr and Configarr read the others')
  k8s/apps/media/media-stack/templates/arr-db-<role>.sealedsecret.yaml     media-stack/arr-db-<role>
      kubernetes.io/basic-auth (username, password) for the CloudNativePG managed role of sonarr, radarr, prowlarr, seerr, seerr-adi, bazarr, cleanuparr;
      the same Secret is the role's passwordSecret AND what the app reads (`<APP>__POSTGRES__PASSWORD`)

Values live in memory and in kubeseal's stdin only (strict scope: the sealed file is bound to its name + namespace).
It refuses to overwrite existing files unless --rotate (or does nothing to them with --missing, which seals only what does not exist
yet: how a NEW app's database role is added without touching a single existing key or password): a rotated API key must be re-synced into Prowlarr's application
links and Seerr's connections, a rotated DB password is picked up by CNPG (`cnpg.io/reload`) and the app's next restart.

Usernames, API keys, and the qBittorrent / Usenet credentials the OWNER provides are not handled here: Usenet provider and
indexer secrets are added later by hand (docs/media-architecture.md), they are not random.

Env: KUBESEAL_CERT (seal offline with this cert) or KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml, asks the
controller for its PUBLIC certificate). This script does NOT commit.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess  # noqa: S404
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "k8s/apps/media/media-stack/templates"
NAMESPACE = "media-stack"

API_KEYS_OUT = UNIT / "arr-api-keys.sealedsecret.yaml"
API_KEY_NAMES = ("SONARR_API_KEY", "RADARR_API_KEY", "PROWLARR_API_KEY", "BAZARR_API_KEY", "SABNZBD_API_KEY")
# CNPG managed roles (the databases they own are declared in templates/arr-db.yaml; the arrs do NOT create their own).
DB_ROLES = ("sonarr", "radarr", "prowlarr", "seerr", "seerr-adi", "bazarr", "cleanuparr")

Sealer = Callable[[dict[str, object]], str]


def db_out(role: str) -> Path:
    return UNIT / f"arr-db-{role}.sealedsecret.yaml"


def api_keys_doc(keys: dict[str, str]) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "arr-api-keys", "namespace": NAMESPACE},
        "type": "Opaque",
        "stringData": keys,
    }


def db_doc(role: str, password: str) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": f"arr-db-{role}",
            "namespace": NAMESPACE,
            # CloudNativePG reloads the role's password when this Secret changes.
            "labels": {"cnpg.io/reload": "true"},
        },
        "type": "kubernetes.io/basic-auth",
        "stringData": {"username": role, "password": password},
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


def build(*, seal: Sealer = kubeseal, out_dir: Path | None = None, missing: bool = False) -> dict[Path, str]:
    """Return {output file: sealed YAML}. `out_dir` redirects the files (tests). `missing`: skip every file that already exists."""

    def target(path: Path) -> Path:
        return out_dir / path.name if out_dir else path

    sealed: dict[Path, str] = {}
    if not (missing and API_KEYS_OUT.exists()):
        # Servarr API keys are 32 hex characters.
        keys = {name: secrets.token_hex(16) for name in API_KEY_NAMES}
        sealed[target(API_KEYS_OUT)] = seal(api_keys_doc(keys))
    for role in DB_ROLES:
        if not (missing and db_out(role).exists()):
            sealed[target(db_out(role))] = seal(db_doc(role, secrets.token_urlsafe(32)))
    return sealed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rotate", action="store_true", help="overwrite existing sealed files (new keys and passwords)")
    parser.add_argument("--missing", action="store_true", help="seal only the files that do not exist yet (a new app's database role); existing secrets stay untouched")
    args = parser.parse_args(argv)

    if subprocess.run(["which", "kubeseal"], capture_output=True, check=False).returncode:  # noqa: S603,S607
        sys.exit("ERROR: 'kubeseal' not found in PATH")
    existing = [p for p in (API_KEYS_OUT, *(db_out(r) for r in DB_ROLES)) if p.exists()]
    if existing and not (args.rotate or args.missing):
        sys.exit("ERROR: already sealed (--missing seals only the new ones, --rotate replaces all of them): " + ", ".join(p.name for p in existing))

    for path, text in build(missing=args.missing).items():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        tmp.replace(path)
        print(f"sealed -> {path.relative_to(ROOT)}")
    print("\nNEXT: commit the files above together (signed) with the chart that consumes them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
