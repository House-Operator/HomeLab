from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr

from k3d_ci.errors import ConfigurationError
from k3d_ci.mirror.reseal import (
    FakeValues,
    MockSecret,
    SealedSecretResealer,
    find_sealed_secret_files,
)
from k3d_ci.yamlio import get_in, load_documents, parse_documents

from .conftest import SEALED_SECRET, FakeSealer, write


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (
            ".dockerconfigjson",
            '{"auths":{"ghcr.io":{"username":"ci","password":"ci","auth":"Y2k6Y2k="}}}',
        ),
        ("settings.json", "{}"),
        ("config.yaml", "{}"),
        ("values.yml", "{}"),
        ("config", "{}"),
        ("passwd", "ci:$7$101$cistubsaltstubsalt$cistubhashstubhashstubhashstubhashstubhashAA"),
        ("password", "ci-mock-not-a-real-secret"),
    ],
)
def test_fake_values_per_key(key: str, expected: str) -> None:
    value = FakeValues().for_key(key)
    assert isinstance(value, SecretStr)
    assert value.get_secret_value() == expected


def test_mock_secret_keeps_identity_and_hides_values() -> None:
    sealed = parse_documents(SEALED_SECRET)[1]
    secret = MockSecret.replacing(sealed, FakeValues(), source="test")
    assert (secret.name, secret.namespace, secret.type) == ("github-oauth", "dex", "Opaque")
    assert secret.labels == {"app": "dex"}
    assert sorted(secret.string_data) == ["client-id", "config.yaml"]
    assert "ci-mock-not-a-real-secret" not in repr(secret)
    assert "ci-mock-not-a-real-secret" in secret.manifest()


def test_mock_secret_falls_back_to_object_metadata() -> None:
    document = parse_documents(
        "kind: SealedSecret\nmetadata: {name: n, namespace: ns}\nspec: {encryptedData: {k: x}}\n"
    )[0]
    secret = MockSecret.replacing(document, FakeValues(), source="test")
    assert (secret.name, secret.namespace) == ("n", "ns")


def test_a_sealed_secret_without_namespace_fails_closed() -> None:
    document = parse_documents("kind: SealedSecret\nmetadata: {name: n}\n")[0]
    with pytest.raises(ConfigurationError):
        MockSecret.replacing(document, FakeValues(), source="test")


def test_reseal_replaces_only_sealed_secrets(tmp_path: Path) -> None:
    path = write(tmp_path, "k8s/a/oddly-named.yaml", SEALED_SECRET)
    sealer = FakeSealer()
    assert SealedSecretResealer(sealer, tmp_path / "cert.pem").reseal_tree(tmp_path) == [path]
    namespace, sealed = load_documents(path)
    assert get_in(namespace, "kind") == "Namespace"
    assert get_in(sealed, "spec", "encryptedData", "client-id") == "AgCIciphertext"
    assert sealer.manifests[0]["stringData"] == {
        "client-id": "ci-mock-not-a-real-secret",
        "config.yaml": "{}",
    }


def test_files_are_found_by_content_not_name(tmp_path: Path) -> None:
    found = write(tmp_path, "k8s/a/settings.yml", SEALED_SECRET)
    mentioned = write(
        tmp_path, "k8s/b/notes.yaml", "# kind: SealedSecret is documented here\na: 1\n"
    )
    write(tmp_path, "k8s/c/plain.yaml", "kind: Secret\n")
    assert find_sealed_secret_files(tmp_path) == [found, mentioned]
    before = mentioned.read_text()
    SealedSecretResealer(FakeSealer(), tmp_path / "cert.pem").reseal_tree(tmp_path)
    assert mentioned.read_text() == before  # nothing to re-seal, so not rewritten


def test_dex_config_gets_a_startable_stub_but_other_config_yaml_stays_generic() -> None:
    fake = FakeValues()
    dex = fake.for_key("config.yaml", secret="dex/dex-config").get_secret_value()
    assert "issuer:" in dex and "type: memory" in dex
    assert fake.for_key("config.yaml", secret="kube-system/cloudflared").get_secret_value() == "{}"


def test_oauth2_proxy_cookie_secret_stub_is_a_valid_length() -> None:
    """oauth2-proxy exits unless the cookie secret is 16, 24 or 32 bytes; the generic stub is 25."""
    fake = FakeValues()
    cookie = fake.for_key("cookie-secret", secret="oauth2-proxy/oauth2-proxy-secrets")
    assert len(cookie.get_secret_value().encode()) in (16, 24, 32)
    other = fake.for_key("cookie-secret", secret="elsewhere/some-secret")
    assert other.get_secret_value() == "ci-mock-not-a-real-secret"
