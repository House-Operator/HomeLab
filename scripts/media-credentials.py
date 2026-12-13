#!/usr/bin/env python3
"""Seal the accounts YOU own for the media stack (k8s/apps/media/media-stack) into ONE SealedSecret.

  scripts/media-credentials.py                         (default: --secret media-credentials)
  k8s/apps/media/media-stack/templates/media-credentials.sealedsecret.yaml      media-stack/media-credentials
      P2PBG_USERNAME P2PBG_PASSWORD               p2pbg.com (private tracker, added to Prowlarr by arr-bootstrap)
      OPENSUBTITLES_USERNAME OPENSUBTITLES_PASSWORD   opensubtitles.com (optional extra Bazarr provider)

  scripts/media-credentials.py --secret jellyfin-admin
  k8s/apps/media/media-stack/templates/jellyfin-admin.sealedsecret.yaml          media-stack/jellyfin-admin
      JELLYFIN_ADMIN_USERNAME JELLYFIN_ADMIN_PASSWORD   the Jellyfin administrator YOU choose: arr-bootstrap completes
      Jellyfin's first-start wizard with it, Seerr signs in with it (that sign-in is Seerr's setup) and you log in with it

  scripts/media-credentials.py --secret alabala-key
  k8s/apps/media/media-stack/templates/alabala-key.sealedsecret.yaml             media-stack/alabala-key
      ALABALA_API_KEY                             the API key of your alabala.net account (alabala.net/apikey.php): arr-bootstrap
                                                  adds the AlaBala indexer to Prowlarr with it

  scripts/media-credentials.py --secret iptv-token
  k8s/apps/media/media-stack/templates/iptv-token.sealedsecret.yaml              media-stack/iptv-token
      IPTV_TOKEN                                  the shared access token of the bulsatcom gateway (its playlist/EPG `?token=`):
                                                  arr-bootstrap adds it to Jellyfin's Live TV tuner and guide URLs

Every account is optional: leave the username empty to skip it (arr-bootstrap then skips that indexer/provider/app and
logs it). The chart references the Secrets with `optional: true`, so the stack also runs without the files.
A Secret is replaced as a whole: to add an account to media-credentials later, run this again and enter ALL its accounts.

Values are typed at a hidden prompt, live in memory and in kubeseal's stdin only (strict scope: the sealed file is bound
to its name + namespace). Nothing is written in plaintext. This script does NOT commit.

Env: KUBESEAL_CERT (seal offline with this cert) or KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml, asks the
controller for its PUBLIC certificate).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import subprocess  # noqa: S404
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "k8s/apps/media/media-stack/templates"
NAMESPACE = "media-stack"
# Secret name -> (output file, [(label shown at the prompt, username key, password key)]); password key None = a single token value
SECRETS = {
    "media-credentials": (
        UNIT / "media-credentials.sealedsecret.yaml",
        (
            ("p2pbg.com", "P2PBG_USERNAME", "P2PBG_PASSWORD"),
            ("opensubtitles.com", "OPENSUBTITLES_USERNAME", "OPENSUBTITLES_PASSWORD"),
        ),
    ),
    "jellyfin-admin": (UNIT / "jellyfin-admin.sealedsecret.yaml", (("Jellyfin admin", "JELLYFIN_ADMIN_USERNAME", "JELLYFIN_ADMIN_PASSWORD"),)),
}
SECRETS["alabala-key"] = (UNIT / "alabala-key.sealedsecret.yaml", (("AlaBala API key", "ALABALA_API_KEY", None),))
SECRETS["iptv-token"] = (UNIT / "iptv-token.sealedsecret.yaml", (("Bulsatcom gateway token", "IPTV_TOKEN", None),))
# kept for the tests: every key any of the Secrets can hold
ACCOUNTS = tuple(account for _, accounts in SECRETS.values() for account in accounts)

Sealer = Callable[[dict[str, object]], str]


def secret_doc(name: str, values: dict[str, str]) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": NAMESPACE},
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


def build(
    accounts: dict[str, tuple[str, str]], *, secret: str = "media-credentials", seal: Sealer = kubeseal, out: Path | None = None
) -> dict[Path, str]:
    """`accounts`: label -> (username, password); accounts with an empty username are skipped. Returns {file: sealed YAML}."""
    default_out, known = SECRETS[secret]
    values: dict[str, str] = {}
    for label, user_key, password_key in known:
        username, password = accounts.get(label, ("", ""))
        if not username:
            continue
        if password_key is None:  # a bare token: the first field carries it
            values[user_key] = username
            continue
        if not password:
            sys.exit(f"ERROR: {label}: a username needs a password")
        values[user_key], values[password_key] = username, password
    if not values:
        sys.exit("ERROR: no account given, nothing to seal")
    return {out or default_out: seal(secret_doc(secret, values))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--secret", choices=sorted(SECRETS), default="media-credentials", help="which Secret to seal (default: media-credentials)")
    args = parser.parse_args(argv)
    if subprocess.run(["which", "kubeseal"], capture_output=True, check=False).returncode:  # noqa: S603,S607
        sys.exit("ERROR: 'kubeseal' not found in PATH")
    accounts: dict[str, tuple[str, str]] = {}
    for label, _, password_key in SECRETS[args.secret][1]:
        if password_key is None:
            accounts[label] = (getpass.getpass(f"{label} (empty = skip): ").strip(), "")
            continue
        username = input(f"{label} username (empty = skip): ").strip()
        accounts[label] = (username, getpass.getpass(f"{label} password: ") if username else "")
    for path, text in build(accounts, secret=args.secret).items():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        tmp.replace(path)
        print(f"sealed -> {path.relative_to(ROOT)}")
    print("\nNEXT: commit the file (signed) and push; arr-bootstrap picks it up on its next run (<= 10 min).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
