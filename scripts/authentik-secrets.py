#!/usr/bin/env python3
"""Seal every secret of the authentik rollout in ONE run, so both sides of each OIDC client always match.

authentik reads the client secrets of Argo CD / Vault / Grafana from its own Secret (blueprints use `!Env`); each of
those systems reads the same value from its own Secret. This script generates every value once and seals it into all
the places that need it (strict scope, nothing is written in plaintext: values live in memory and in kubeseal's stdin):

  k8s/apps/auth/authentik/manifests/authentik-secrets.sealedsecret.yaml        authentik/authentik-secrets
  k8s/infra/controllers/argocd/manifests/oidc-authentik.sealedsecret.yaml      argocd/argocd-oidc-authentik
  k8s/apps/security/vault/manifests/authentik-client.sealedsecret.yaml         vault/authentik-vault-client
  k8s/infra/monitoring/monitoring-config/manifests/grafana-oidc.sealedsecret.yaml   monitoring/grafana-oidc

Needs a GitHub OAuth app for authentik. Create a NEW one (recommended), or add the callback URL below to the app Dex
uses and pass --github-from-dex to reuse its credentials from the live `dex-config` Secret (admin kubeconfig needed).

  scripts/authentik-secrets.py --admin-email you@example.com [--github-from-dex]

Re-running rotates everything consistently (commit all four files together; restart is automatic: authentik
re-applies blueprints when an !Env value changes, the consumers pick the new Secret at their next restart).
The first-start admin password (`akadmin`) is only read by authentik on its FIRST start against an empty database.

Env: KUBESEAL_CERT (seal offline with this cert) or KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml, asks the
controller). This script does NOT commit.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import secrets
import string
import subprocess  # noqa: S404
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# authentik sends this exact URL, trailing slash included; GitHub rejects a registered URL without it.
CALLBACK = "https://auth.ogizhelev.com/source/oauth/callback/github/"

AUTHENTIK_OUT = ROOT / "k8s/apps/auth/authentik/manifests/authentik-secrets.sealedsecret.yaml"
# Keys of authentik/authentik-secrets: settings read by authentik itself + every value a blueprint reads with !Env.
AUTHENTIK_KEYS = (
    "AUTHENTIK_SECRET_KEY",
    "AUTHENTIK_BOOTSTRAP_PASSWORD_HASH",
    "AUTHENTIK_BOOTSTRAP_EMAIL",
    "GITHUB_CLIENT_ID",
    "GITHUB_CLIENT_SECRET",
    "ARGOCD_CLIENT_SECRET",
    "VAULT_CLIENT_SECRET",
    "GRAFANA_CLIENT_SECRET",
)
# (authentik env key, namespace, Secret name, key inside it, labels, output file)
CONSUMERS = (
    (
        "ARGOCD_CLIENT_SECRET",
        "argocd",
        "argocd-oidc-authentik",
        "clientSecret",
        {"app.kubernetes.io/part-of": "argocd"},
        ROOT / "k8s/infra/controllers/argocd/manifests/oidc-authentik.sealedsecret.yaml",
    ),
    (
        "VAULT_CLIENT_SECRET",
        "vault",
        "authentik-vault-client",
        "clientSecret",
        {},
        ROOT / "k8s/apps/security/vault/manifests/authentik-client.sealedsecret.yaml",
    ),
    (
        "GRAFANA_CLIENT_SECRET",
        "monitoring",
        "grafana-oidc",
        "GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET",
        {},
        ROOT / "k8s/infra/monitoring/monitoring-config/manifests/grafana-oidc.sealedsecret.yaml",
    ),
)

Sealer = Callable[[dict[str, object]], str]


# authentik >= 2026.11 REFUSES to start (crash loop) when the bootstrap hash does not match its bundled Django's
# parameters: algorithm pbkdf2_sha256, this iteration count (Django 5.2: 1,000,000) and a Django-style salt
# (alphanumeric, 22 chars, i.e. >= 128 estimated bits). If a later authentik bumps Django, take the new count from
# `docker run --rm -i ghcr.io/goauthentik/server:<version> hash_password` and update it here.
PBKDF2_ITERATIONS = 1_000_000
SALT_ALPHABET = string.ascii_letters + string.digits
SALT_LENGTH = 22


def django_pbkdf2(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    """A Django-style password hash (what AUTHENTIK_BOOTSTRAP_PASSWORD_HASH expects): no plaintext in the Secret."""
    salt = "".join(secrets.choice(SALT_ALPHABET) for _ in range(SALT_LENGTH))
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${base64.b64encode(digest).decode()}"


def secret_doc(name: str, namespace: str, data: dict[str, str], labels: dict[str, str]) -> dict[str, object]:
    meta: dict[str, object] = {"name": name, "namespace": namespace}
    if labels:
        meta["labels"] = labels
    return {"apiVersion": "v1", "kind": "Secret", "metadata": meta, "type": "Opaque", "stringData": data}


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


def github_from_dex() -> tuple[str, str]:
    """Read the GitHub OAuth app id/secret out of the live Dex config (Dex is still running at this point)."""
    import yaml  # noqa: PLC0415  (only this optional path needs PyYAML)

    kubeconfig = os.environ.get("KUBECONFIG_HOMELAB", str(Path.home() / ".kube/homelab-prod.yaml"))
    raw = subprocess.run(  # noqa: S603
        ["kubectl", "--kubeconfig", kubeconfig, "-n", "dex", "get", "secret", "dex-config", "-o", "json"],  # noqa: S607
        capture_output=True,
        check=True,
    ).stdout
    config = yaml.safe_load(base64.b64decode(json.loads(raw)["data"]["config.yaml"]))
    for connector in config.get("connectors") or []:
        if connector.get("type") == "github":
            return connector["config"]["clientID"], connector["config"]["clientSecret"]
    sys.exit("ERROR: no github connector in the live dex-config")


def build(
    *,
    admin_email: str,
    admin_password: str,
    github_id: str,
    github_secret: str,
    seal: Sealer = kubeseal,
    out_dir: Path | None = None,
) -> dict[Path, str]:
    """Return {output file: sealed YAML}. `out_dir` redirects the files (tests)."""
    client_secrets = {env: secrets.token_urlsafe(48) for env, *_ in CONSUMERS}
    values = {
        "AUTHENTIK_SECRET_KEY": secrets.token_urlsafe(60),
        "AUTHENTIK_BOOTSTRAP_PASSWORD_HASH": django_pbkdf2(admin_password),
        "AUTHENTIK_BOOTSTRAP_EMAIL": admin_email,
        "GITHUB_CLIENT_ID": github_id,
        "GITHUB_CLIENT_SECRET": github_secret,
        **client_secrets,
    }
    assert set(values) == set(AUTHENTIK_KEYS)  # noqa: S101  (the key list is also what the blueprint test checks)

    def target(path: Path) -> Path:
        return out_dir / path.name if out_dir else path

    sealed = {target(AUTHENTIK_OUT): seal(secret_doc("authentik-secrets", "authentik", values, {}))}
    for env, namespace, name, key, labels, path in CONSUMERS:
        sealed[target(path)] = seal(secret_doc(name, namespace, {key: client_secrets[env]}, labels))
    return sealed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--admin-email", required=True, help="e-mail of the akadmin break-glass account")
    parser.add_argument("--github-from-dex", action="store_true", help="reuse the GitHub OAuth app of the live Dex")
    args = parser.parse_args(argv)

    for binary in ("kubeseal", "kubectl"):
        if subprocess.run(["which", binary], capture_output=True, check=False).returncode:  # noqa: S603,S607
            sys.exit(f"ERROR: '{binary}' not found in PATH")

    password = getpass.getpass("akadmin password (break-glass account, 12+ chars): ")
    if len(password) < 12 or password != getpass.getpass("again: "):
        sys.exit("ERROR: passwords differ or are shorter than 12 characters")
    if args.github_from_dex:
        github_id, github_secret = github_from_dex()
    else:
        github_id = input("GitHub OAuth app client id: ").strip()
        github_secret = getpass.getpass("GitHub OAuth app client secret: ").strip()
    if not github_id or not github_secret:
        sys.exit("ERROR: GitHub client id/secret are required")

    sealed = build(
        admin_email=args.admin_email,
        admin_password=password,
        github_id=github_id,
        github_secret=github_secret,
    )
    for path, text in sealed.items():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        tmp.replace(path)
        print(f"sealed -> {path.relative_to(ROOT)}")
    print(
        "\nNEXT:\n"
        f"  1. GitHub OAuth app: authorization callback URL must be exactly  {CALLBACK}\n"
        "  2. commit the four files above, push, mark the PR ready, merge\n"
        "  3. follow the rollout checklist in docs/auth-audit.md (Argo deploys authentik-db, then authentik)\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
