"""The internal CA is trusted on top of the system roots; the committed file is a public certificate only."""

from __future__ import annotations

import ssl
from pathlib import Path

import pytest

from homelab_bootstrap import tls

REPO = Path(__file__).resolve().parents[3]
CA_FILE = REPO / "ci/internal-ca.crt"


def subjects(context: ssl.SSLContext) -> list[str]:
    return [str(cert.get("subject", ())) for cert in context.get_ca_certs()]


def test_committed_ca_is_one_public_certificate() -> None:
    text = CA_FILE.read_text()
    assert text.count("BEGIN CERTIFICATE") == 1
    assert "PRIVATE KEY" not in text


def test_env_override_adds_the_internal_ca() -> None:
    context = tls.trust_context({tls.CA_ENV: str(CA_FILE)})
    assert any("prod-internal-ca" in subject for subject in subjects(context))


def test_default_file_is_used_relative_to_the_working_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(REPO)
    assert tls.internal_ca_file({}) == tls.CA_DEFAULT
    assert any("prod-internal-ca" in subject for subject in subjects(tls.trust_context({})))


def test_without_a_file_only_the_system_roots_are_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert tls.internal_ca_file({}) is None
    assert not any("prod-internal-ca" in subject for subject in subjects(tls.trust_context({})))


def test_unreadable_override_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        tls.trust_context({tls.CA_ENV: str(tmp_path / "missing.crt")})
