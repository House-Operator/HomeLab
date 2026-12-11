"""scripts/authentik-secrets.py: one run seals every secret, and both sides of each OIDC client get the SAME value."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("authentik_secrets", ROOT / "scripts/authentik-secrets.py")
assert _spec and _spec.loader
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class FakeSealer:
    """Records the plaintext Secret documents instead of sealing them (kubeseal needs the cluster key)."""

    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}

    def __call__(self, doc: dict) -> str:
        name = f"{doc['metadata']['namespace']}/{doc['metadata']['name']}"
        self.docs[name] = doc
        return f"sealed:{name}\n"


@pytest.fixture
def run(tmp_path: Path) -> tuple[dict[Path, str], FakeSealer]:
    sealer = FakeSealer()
    out = script.build(
        admin_email="admin@example.com",
        admin_password="correct horse battery",
        github_id="gh-id",
        github_secret="gh-secret",
        seal=sealer,
        out_dir=tmp_path,
    )
    return out, sealer


def test_writes_all_four_files(run: tuple[dict[Path, str], FakeSealer]) -> None:
    out, _ = run
    assert sorted(p.name for p in out) == [
        "authentik-client.sealedsecret.yaml",
        "authentik-secrets.sealedsecret.yaml",
        "grafana-oidc.sealedsecret.yaml",
        "oidc-authentik.sealedsecret.yaml",
    ]


@pytest.mark.parametrize(
    ("authentik_key", "consumer", "consumer_key"),
    [
        ("ARGOCD_CLIENT_SECRET", "argocd/argocd-oidc-authentik", "clientSecret"),
        ("VAULT_CLIENT_SECRET", "vault/authentik-vault-client", "clientSecret"),
        ("GRAFANA_CLIENT_SECRET", "monitoring/grafana-oidc", "GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET"),
    ],
)
def test_both_sides_of_a_client_hold_the_same_secret(run, authentik_key: str, consumer: str, consumer_key: str) -> None:
    _, sealer = run
    ours = sealer.docs["authentik/authentik-secrets"]["stringData"][authentik_key]
    theirs = sealer.docs[consumer]["stringData"][consumer_key]
    assert ours == theirs
    assert len(ours) >= 48


def test_authentik_secret_has_exactly_the_documented_keys(run) -> None:
    _, sealer = run
    assert set(sealer.docs["authentik/authentik-secrets"]["stringData"]) == set(script.AUTHENTIK_KEYS)


def test_argocd_secret_carries_the_part_of_label(run) -> None:
    """Argo CD only resolves `$secret:key` references from Secrets labelled part-of argocd."""
    _, sealer = run
    assert sealer.docs["argocd/argocd-oidc-authentik"]["metadata"]["labels"] == {"app.kubernetes.io/part-of": "argocd"}


def test_bootstrap_password_is_stored_hashed_not_plain(run) -> None:
    _, sealer = run
    values = sealer.docs["authentik/authentik-secrets"]["stringData"]
    assert "correct horse battery" not in json.dumps(values)
    algorithm, iterations, salt, digest = values["AUTHENTIK_BOOTSTRAP_PASSWORD_HASH"].split("$")
    assert algorithm == "pbkdf2_sha256"
    # authentik >= 2026.11 rejects (and crash-loops on) imported hashes whose parameters differ from its
    # bundled Django's: 1,000,000 iterations and a Django-style salt (22 alphanumerics = 131 bits >= 128).
    assert int(iterations) == 1_000_000
    assert len(salt) == 22
    assert salt.isalnum()
    expected = hashlib.pbkdf2_hmac("sha256", b"correct horse battery", salt.encode(), int(iterations))
    assert base64.b64decode(digest) == expected


def test_every_run_rotates_everything() -> None:
    def once() -> dict:
        sealer = FakeSealer()
        script.build(admin_email="a@b.c", admin_password="x" * 12, github_id="i", github_secret="s", seal=sealer)
        return sealer.docs["authentik/authentik-secrets"]["stringData"]

    first, second = once(), once()
    assert first["AUTHENTIK_SECRET_KEY"] != second["AUTHENTIK_SECRET_KEY"]
    assert first["ARGOCD_CLIENT_SECRET"] != second["ARGOCD_CLIENT_SECRET"]


def test_outputs_default_to_the_repo_paths() -> None:
    sealer = FakeSealer()
    out = script.build(admin_email="a@b.c", admin_password="x" * 12, github_id="i", github_secret="s", seal=sealer)
    assert all(p.is_file() for p in out), "the script must overwrite the committed placeholder files"
