"""`homelab-bootstrap state …`: what CI calls."""

from __future__ import annotations

import pytest

from homelab_bootstrap import cli
from homelab_bootstrap.errors import ConfigurationError

R2_ENV = {
    "R2_S3_API": "https://acct.r2.cloudflarestorage.com",
    "R2_BUCKET": "bucket",
    "R2_ACCESS_KEY_ID": "AKIAEXAMPLE",
    "R2_SECRET_ACCESS_KEY": "secret-example",
}


def test_the_lock_holder_is_named_after_the_github_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("STATE_OWNER", raising=False)
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert cli.state_owner_from_env() == "github-run-42-2"
    monkeypatch.setenv("STATE_OWNER", "me")
    assert cli.state_owner_from_env() == "me"


def test_the_lock_holder_must_be_named_outside_github(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("STATE_OWNER", "GITHUB_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigurationError, match="STATE_OWNER"):
        cli.state_owner_from_env()


@pytest.mark.parametrize("missing", sorted(R2_ENV))
def test_missing_r2_settings_are_reported(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    for name, value in R2_ENV.items():
        monkeypatch.setenv(name, "" if name == missing else value)
    with pytest.raises(ConfigurationError, match=missing):
        cli.cmd_state(cli.parser().parse_args(["state", "lock"]))


def test_the_subcommands_exist() -> None:
    parser = cli.parser()
    assert parser.parse_args(["state", "pull", "dir"]).directory == "dir"
    assert parser.parse_args(["state", "push", "dir"]).action == "push"
    assert parser.parse_args(["state", "lock"]).action == "lock"
    assert parser.parse_args(["state", "unlock"]).action == "unlock"
