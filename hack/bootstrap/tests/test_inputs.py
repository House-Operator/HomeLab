# pyright: basic
from __future__ import annotations

import pytest

from conftest import INPUT_YAML, SECRETS
from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.inputs import parse
from homelab_bootstrap.redact import REDACTOR, scrub


def test_valid_input_parses_and_hides_secrets(inputs) -> None:
    assert inputs.runner.vmid == 910
    assert [n.vlan for n in inputs.runner.nics] == [4, None]
    assert inputs.runner.memory_mb == 2048
    assert SECRETS["restic"] not in repr(inputs)
    assert SECRETS["tofu"] not in str(inputs.tofu)
    assert SECRETS["restic"] in inputs.secret_values()


@pytest.mark.parametrize(
    ("old", "new", "fragment"),
    [
        (SECRETS["tofu"], "short", "state_passphrase"),
        ("SHA256:" + "A" * 43, "SHA256:nope", "ssh_host_fingerprint"),
        (
            "https://example.r2.cloudflarestorage.com",
            "http://example.r2.cloudflarestorage.com",
            "s3_api",
        ),
        ("{ip: dhcp}", "{ip: 10.10.6.30}", "runner.nics"),
        ("vmid: 910", "vmid: 5", "vmid"),
        ("homelab-backups", "Bad Bucket!", "bucket"),
    ],
)
def test_invalid_values_are_rejected_without_echoing_them(
    old: str, new: str, fragment: str
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        parse(INPUT_YAML.replace(old, new))
    message = str(caught.value)
    assert fragment in message
    for secret in SECRETS.values():
        assert secret not in message


def test_unknown_and_missing_fields_are_rejected() -> None:
    with pytest.raises(ConfigurationError, match=r"extra|Extra"):
        parse(INPUT_YAML + "surprise: true\n")
    with pytest.raises(ConfigurationError, match="restic"):
        parse(INPUT_YAML.replace(f"restic:\n  password: {SECRETS['restic']}\n", ""))


def test_secret_in_a_bad_field_is_still_redacted_afterwards() -> None:
    broken = INPUT_YAML.replace("vmid: 910", "vmid: nope")
    with pytest.raises(ConfigurationError):
        parse(broken)
    assert SECRETS["restic"] not in scrub(
        f"leaked {SECRETS['restic']}"
    )  # registered before validation
    assert REDACTOR.scrub(SECRETS["r2_secret"]) != SECRETS["r2_secret"]


def test_not_yaml_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError):
        parse("a: [unclosed")
    with pytest.raises(ConfigurationError):
        parse("- just\n- a list\n")


def test_nic_rules() -> None:
    base = INPUT_YAML.replace("- {ip: dhcp}\n", "- {ip: 10.10.6.30/24, gateway: 10.10.6.1}\n")
    assert parse(base).runner.nics[1].gateway == "10.10.6.1"
    with pytest.raises(ConfigurationError, match="static"):
        parse(INPUT_YAML.replace("- {ip: dhcp}\n", "- {ip: dhcp, gateway: 10.10.6.1}\n"))
    with pytest.raises(ConfigurationError, match="at most one"):
        parse(
            base.replace(
                "{vlan: 4, ip: dhcp, firewall: true}", "{ip: 10.10.4.9/24, gateway: 10.10.4.1}"
            )
        )
