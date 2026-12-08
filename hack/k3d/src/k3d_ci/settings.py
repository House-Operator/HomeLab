"""Configuration from the environment, validated by pydantic-settings.

GitHub Actions provides most of it. Secrets are pydantic `SecretStr`: they render as
`**********` in every repr, log line and dump, are unwrapped with `.get_secret_value()` only
at the single place each one is used, and are withheld from every child process.
"""

from __future__ import annotations

from pathlib import Path
from typing import get_args

from pydantic import AliasChoices, Field, PositiveInt, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from k3d_ci.config import ValidateTimings


class Settings(BaseSettings):
    """Environment variables this tool reads (no .env file is ever loaded)."""

    model_config = SettingsConfigDict(
        frozen=True, extra="ignore", env_ignore_empty=True, validate_by_name=True
    )

    github_actions: bool = Field(default=False, validation_alias="GITHUB_ACTIONS")
    runner_debug: bool = Field(default=False, validation_alias="RUNNER_DEBUG")
    # Publishes the mirror commit (GitHub signs it) and deletes the mirror branch.
    github_token: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GITHUB_TOKEN", "GH_TOKEN")
    )
    github_repository: str | None = Field(default=None, validation_alias="GITHUB_REPOSITORY")
    github_api_url: str = Field(default="https://api.github.com", validation_alias="GITHUB_API_URL")
    github_graphql_url: str = Field(
        default="https://api.github.com/graphql", validation_alias="GITHUB_GRAPHQL_URL"
    )
    github_sha: str | None = Field(default=None, validation_alias="GITHUB_SHA")
    github_step_summary: Path | None = Field(default=None, validation_alias="GITHUB_STEP_SUMMARY")
    ci_ref: str | None = Field(default=None, validation_alias="CI_REF")
    appear_timeout: PositiveInt = Field(default=420, validation_alias="APPEAR_TIMEOUT")
    health_timeout: PositiveInt = Field(default=1200, validation_alias="HEALTH_TIMEOUT")
    stable_polls: PositiveInt = Field(default=2, validation_alias="STABLE_POLLS")
    poll_interval: PositiveInt = Field(default=20, validation_alias="POLL_INTERVAL")

    @field_validator("github_api_url", "github_graphql_url")
    @classmethod
    def _https_only(cls, url: str) -> str:
        if not url.startswith("https://"):
            raise ValueError("GitHub API URLs must use https://")
        return url.rstrip("/")

    @property
    def timings(self) -> ValidateTimings:
        return ValidateTimings(
            appear_timeout=self.appear_timeout,
            health_timeout=self.health_timeout,
            stable_polls=self.stable_polls,
            poll_interval=self.poll_interval,
        )

    @classmethod
    def secret_env_names(cls) -> frozenset[str]:
        """Names of the environment variables that hold `SecretStr` fields."""
        names: set[str] = set()
        for field in cls.model_fields.values():
            if field.annotation is not SecretStr and SecretStr not in get_args(field.annotation):
                continue
            alias = field.validation_alias
            if isinstance(alias, AliasChoices):
                names.update(choice for choice in alias.choices if isinstance(choice, str))
            elif isinstance(alias, str):
                names.add(alias)
        return frozenset(names)
