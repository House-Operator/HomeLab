from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from k3d_ci.config import CiRef, ClusterConfig, RepoLayout
from k3d_ci.errors import ConfigurationError
from k3d_ci.settings import Settings
from k3d_ci.state import RunState

from .conftest import REPO_ROOT

SETTINGS_ENV = (
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GITHUB_ACTIONS",
    "GITHUB_API_URL",
    "CI_REF",
    "APPEAR_TIMEOUT",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in SETTINGS_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("name", ["ci/k3d/42-1-1", "ci/k3d/mq-9-2", "ci/k3d/local-1"])
def test_ci_ref_accepts_names_under_ci_k3d(name: str) -> None:
    assert CiRef.of(name).qualified == f"refs/heads/{name}"


@pytest.mark.parametrize("name", ["main", "ci/k3d/", "ci/k3dx/1", "refs/heads/ci/k3d/1", ""])
def test_ci_ref_refuses_everything_else(name: str) -> None:
    with pytest.raises(ConfigurationError):
        CiRef.of(name)


def test_ci_ref_resolution_order() -> None:
    sha = "0123456789abcdef"
    resolve = CiRef.resolve
    assert resolve("ci/k3d/cli", from_env="ci/k3d/env", github_sha=sha).name == "ci/k3d/cli"
    assert resolve(None, from_env="ci/k3d/env", github_sha=sha).name == "ci/k3d/env"
    assert resolve(None, from_env=None, github_sha=sha).name == "ci/k3d/0123456789ab"
    local = resolve(None, from_env=None, github_sha=None, clock=lambda: 1700000000.9)
    assert local.name == "ci/k3d/local-1700000000"


def test_cluster_config_reads_the_repo_k3d_yaml() -> None:
    cluster = ClusterConfig.load(RepoLayout(REPO_ROOT).k3d_config)
    assert (cluster.name, cluster.kube_context) == ("homelab-ci", "k3d-homelab-ci")


def test_token_is_masked_in_every_rendering(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("GH_TOKEN", "ghp_example_not_a_real_token")
    settings = Settings()
    assert isinstance(settings.github_token, SecretStr)
    assert settings.github_token.get_secret_value() == "ghp_example_not_a_real_token"
    for rendering in (repr(settings), str(settings), settings.model_dump_json()):
        assert "ghp_example" not in rendering


def test_secret_env_names_come_from_the_secret_fields() -> None:
    assert Settings.secret_env_names() == {"GITHUB_TOKEN", "GH_TOKEN"}


def test_empty_values_are_unset_and_timings_are_validated(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CI_REF", "")
    clean_env.setenv("APPEAR_TIMEOUT", "30")
    settings = Settings()
    assert settings.ci_ref is None
    assert settings.timings.appear_timeout == 30
    clean_env.setenv("APPEAR_TIMEOUT", "0")
    with pytest.raises(ValidationError):
        Settings()


def test_github_api_must_be_https(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("GITHUB_API_URL", "http://api.github.com")
    with pytest.raises(ValidationError):
        Settings()


def test_run_state_round_trips_privately(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    RunState(ci_ref="ci/k3d/local-1").save(path)
    assert RunState.load(path) == RunState(ci_ref="ci/k3d/local-1")
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigurationError):
        RunState.load(path)
    RunState.clear(path)
    assert RunState.load(path) is None
