"""Central scrubbing of anything that must never be printed.

Every secret value is registered the moment it is known (decrypted input, generated tokens,
one-time outputs of other tools). All logging, child-process output and error messages pass
through `scrub`, which also masks IPv4 addresses and MAC addresses (LAN topology).
"""

from __future__ import annotations

import re
import threading

MASK = "********"
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
MAC = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
MIN_SECRET_LENGTH = 4  # shorter values would shred ordinary words; validators enforce longer ones


class Redactor:
    def __init__(self) -> None:
        self._values: set[str] = set()
        self._pattern: re.Pattern[str] | None = None
        self._lock = threading.Lock()

    def register(self, *values: str) -> None:
        """Register secret values (and, for multi-line ones such as PEM keys, every line)."""
        with self._lock:
            for value in values:
                for candidate in (value, *value.splitlines()):
                    stripped = candidate.strip()
                    if len(stripped) >= MIN_SECRET_LENGTH:
                        self._values.add(stripped)
            self._pattern = None

    def _compiled(self) -> re.Pattern[str] | None:
        with self._lock:
            if self._pattern is None and self._values:
                # longest first, so a secret that contains another one is masked as a whole
                ordered = sorted(self._values, key=len, reverse=True)
                self._pattern = re.compile("|".join(re.escape(value) for value in ordered))
            return self._pattern

    def mask_registered(self, text: str) -> str:
        """Mask registered secrets only (for operator instructions that must show addresses)."""
        pattern = self._compiled()
        return pattern.sub(MASK, text) if pattern is not None else text

    def scrub(self, text: str) -> str:
        text = self.mask_registered(text)
        text = MAC.sub("xx:xx:xx:xx:xx:xx", text)
        return IPV4.sub("x.x.x.x", text)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()
            self._pattern = None


REDACTOR = Redactor()


def scrub(text: str) -> str:
    return REDACTOR.scrub(text)


def mask_registered(text: str) -> str:
    return REDACTOR.mask_registered(text)
