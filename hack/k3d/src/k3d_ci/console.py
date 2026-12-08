"""Console output: logging and GitHub Actions integration (groups, annotations, job summary).

No secret ever reaches this module: secrets are pydantic `SecretStr` values everywhere (they
render as `**********`) and are unwrapped only at the one place each is used.
"""

from __future__ import annotations

import logging
import secrets
import sys
import traceback
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

LOGGER_NAME = "k3d_ci"

log = logging.getLogger(LOGGER_NAME)


@dataclass
class _ConsoleMode:
    github_actions: bool = False


_MODE = _ConsoleMode()


def escape_command_value(text: str) -> str:
    """Escape text for a GitHub Actions workflow command (annotation, group title)."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


class _ConsoleFormatter(logging.Formatter):
    """Plain messages; warnings and errors become GitHub Actions annotations in Actions."""

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if record.levelno < logging.WARNING:
            return message
        level = "error" if record.levelno >= logging.ERROR else "warning"
        if _MODE.github_actions:
            return f"::{level}::{escape_command_value(message)}"
        return f"{level.upper()}: {message}"


def configure_logging(*, verbose: bool, github_actions: bool) -> None:
    _MODE.github_actions = github_actions
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_ConsoleFormatter("%(message)s"))
    log.handlers[:] = [handler]
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.propagate = False


def log_unexpected_error() -> None:
    log.error("unexpected error:\n%s", traceback.format_exc())


@contextmanager
def section(title: str) -> Generator[None]:
    """A titled block of output: a collapsible group in GitHub Actions, a banner locally."""
    if not _MODE.github_actions:
        log.info("\n=== %s ===", title)
        yield
        return
    log.info("::group::%s", escape_command_value(title))
    try:
        yield
    finally:
        log.info("::endgroup::")


@contextmanager
def untrusted_output() -> Generator[None]:
    """Stop GitHub Actions from executing workflow commands hidden in text we did not author
    (cluster messages, manifest content)."""
    if not _MODE.github_actions:
        yield
        return
    token = secrets.token_hex(16)
    log.info("::stop-commands::%s", token)
    try:
        yield
    finally:
        log.info("::%s::", token)


def append_step_summary(markdown: str, target: Path | None) -> None:
    """Append markdown to the GitHub Actions job summary (a no-op without a target)."""
    if target is not None:
        with target.open("a", encoding="utf-8") as summary:
            summary.write(markdown)
