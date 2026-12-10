"""Everything that leaves these scripts goes through here: sanitised text and workflow outputs.

The threats (OWASP A03 injection, A09 logging failures): a file name or git message that carries
a workflow command (`::add-mask::`, `::set-output`), markdown or an @-mention into a PR comment,
control characters, or a credential. `Sanitizer` removes the first four and masks registered
secrets; `WorkflowOutput` is the only writer of $GITHUB_OUTPUT and of log annotations.
"""

from __future__ import annotations

import os
import secrets
import sys
from collections.abc import Iterable
from pathlib import Path

MASK = "***"
LINE_LIMIT = 300
BLOCK_LIMIT = 4000


class Sanitizer:
    """Turns untrusted text (file names, git output) into text that is safe to log and to post."""

    def __init__(self, secrets_to_mask: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        self.register(*secrets_to_mask)

    def register(self, *values: str) -> None:
        self._secrets |= {value for value in values if len(value) >= 4}  # noqa: PLR2004

    def mask(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, MASK)
        return text

    def line(self, text: str, limit: int = LINE_LIMIT) -> str:
        """One printable line: control characters and runs of whitespace collapse to one space."""
        printable = "".join(ch if ch.isprintable() else " " for ch in text)
        collapsed = " ".join(self.mask(printable).split())
        if collapsed.startswith("::"):  # would be read as a workflow command at line start
            collapsed = "\u200b" + collapsed
        return collapsed[:limit] + ("…" if len(collapsed) > limit else "")

    def block(self, text: str, limit: int = BLOCK_LIMIT) -> str:
        """Several lines for a PR comment; control characters and secrets removed."""
        lines = [
            "".join(ch if ch.isprintable() else " " for ch in self.mask(raw)).rstrip()
            for raw in text.splitlines()
        ]
        joined = "\n".join(lines).strip()
        return joined[:limit] + ("…" if len(joined) > limit else "")

    def code(self, text: str) -> str:
        """A markdown code span that cannot be closed early, mention anybody or render HTML."""
        return "`" + self.line(text).replace("`", "'") + "`"


class WorkflowOutput:
    """Writes step outputs and annotations for GitHub Actions."""

    def __init__(self, sanitizer: Sanitizer, output_file: str | None = None) -> None:
        self._sanitizer = sanitizer
        self._file = output_file if output_file is not None else os.environ.get("GITHUB_OUTPUT")

    def set(self, name: str, value: str) -> None:
        """A single-line output (name and value are program-controlled, not untrusted)."""
        if "\n" in value or "=" in name:
            raise ValueError("outputs set with set() must be one line")
        self._append(f"{name}={value}\n")

    def set_text(self, name: str, text: str) -> None:
        """A multi-line output; the end marker is random so the text cannot close it early."""
        marker = f"EOF_{secrets.token_hex(16)}"
        self._append(f"{name}<<{marker}\n{text}\n{marker}\n")

    def notice(self, text: str) -> None:
        print(f"::notice::{self._sanitizer.line(text)}")  # noqa: T201

    def warning(self, text: str) -> None:
        print(f"::warning::{self._sanitizer.line(text)}")  # noqa: T201

    def error(self, text: str) -> None:
        print(f"::error::{self._sanitizer.line(text)}")  # noqa: T201

    def add_mask(self, value: str) -> None:
        """Ask the runner to hide `value` in every later log line (derived secrets, e.g. base64)."""
        if value:
            self._command("add-mask", value)

    @staticmethod
    def _command(name: str, value: str) -> None:
        """Write one workflow command to the runner. Only `add-mask` carries a secret on purpose:
        that line is how the runner is told to HIDE it (it is consumed, not shown in the log)."""
        sys.stdout.write(f"::{name}::{value}\n")

    def _append(self, text: str) -> None:
        if self._file:
            with Path(self._file).open("a", encoding="utf-8") as handle:
                handle.write(text)
