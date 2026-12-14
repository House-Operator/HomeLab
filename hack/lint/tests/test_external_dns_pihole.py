"""external-dns (Pi-hole): the wildcard redirect route must not reach Pi-hole, and only .lan names are managed."""

import re
from pathlib import Path
from typing import Any

import yaml

VALUES = Path(__file__).resolve().parents[3] / "k8s/infra/network/external-dns/values-pihole.yaml"


def args() -> dict[str, str]:
    values: dict[str, Any] = yaml.safe_load(VALUES.read_text())
    return dict(a.removeprefix("--").partition("=")[::2] for a in values["extraArgs"])


def managed(name: str) -> bool:
    """external-dns' regex filter: the exclusion is checked first, then the inclusion."""
    a = args()
    return not re.search(a["regex-domain-exclusion"], name) and bool(re.search(a["regex-domain-filter"], name))


def test_wildcard_names_never_reach_pihole_but_every_lan_host_does() -> None:
    assert not managed("*.lan"), "Pi-hole answers 'cannot return wildcard' and aborts the whole run, so new hosts miss their record"
    assert all(managed(n) for n in ("cleanuparr.lan", "code.hass.lan", "vault.lan"))


def test_only_lan_names_are_managed() -> None:
    assert not any(managed(n) for n in ("ogizhelev.com", "auth.ogizhelev.com", "lan"))


def test_the_list_filter_is_not_used_because_a_regex_filter_overrides_it() -> None:
    assert yaml.safe_load(VALUES.read_text()).get("domainFilters") in (None, [])
