"""Console output. Everything printed passes through the redactor; prompts never echo."""

from __future__ import annotations

import getpass
import logging
import sys
from collections.abc import Generator
from contextlib import contextmanager

from homelab_bootstrap.redact import mask_registered, scrub

log = logging.getLogger("homelab_bootstrap")


class _ScrubbingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub(record.getMessage())
        record.args = None
        return True


def configure_logging(*, verbose: bool) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(_ScrubbingFilter())
    log.handlers[:] = [handler]
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.propagate = False


@contextmanager
def section(title: str) -> Generator[None]:
    log.info("\n=== %s ===", title)
    yield


def ask_hidden(prompt: str) -> str:
    """Read a secret from the terminal without echo (never from argv or the environment)."""
    return getpass.getpass(prompt)


def ask(prompt: str) -> str:
    sys.stdout.write(prompt)
    sys.stdout.flush()
    return sys.stdin.readline().strip()


def is_interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def show(text: str) -> None:
    """Operator instructions: secrets masked, but addresses kept (they must be copy-pasteable)."""
    sys.stdout.write(mask_registered(text) + "\n")
    sys.stdout.flush()
