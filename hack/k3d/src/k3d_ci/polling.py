"""Waiting for a condition with a deadline (the scripts' `kubectl wait` / poll loops)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from k3d_ci.console import log
from k3d_ci.errors import ClusterError


@dataclass(frozen=True)
class Poller:
    """Polls a condition until it holds or a timeout passes. The clock and sleep are
    injectable so callers can be tested without waiting."""

    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep

    def until(
        self, condition: Callable[[], bool], *, timeout: float, interval: float = 2.0
    ) -> bool:
        """True once `condition` holds; False if `timeout` seconds pass first. A cluster
        API error counts as "not yet" (the API server may be restarting)."""
        deadline = self.clock() + timeout
        while True:
            if self._holds(condition):
                return True
            if self.clock() >= deadline:
                return False
            self.sleep(interval)

    @staticmethod
    def _holds(condition: Callable[[], bool]) -> bool:
        try:
            return condition()
        except ClusterError as error:
            log.debug("not ready yet: %s", error)
            return False
