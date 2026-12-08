"""Wait for the Argo CD stack to come up and assert it is healthy. Fails closed.

Argo CD auto-syncs (root keeps syncPolicy.automated): root creates the child Applications,
which auto-sync. Nothing here drives a sync; this only reads Application state.

Gate:
1. The child Applications Argo CD created must exactly match those defined in the repo's
   application*.yaml files (minus `expect: skip`, which the mirror removes). Missing AND
   unexpected apps fail the run: a root that cannot render would otherwise create nothing
   and "pass" with only itself gated.
2. Every gated Application (root included) must pass `AppStatus.passes` for `stable_polls`
   consecutive polls, so a snapshot taken mid-hook cannot pass.

Apps annotated `expect: degraded` are reported but not gated. Smoke tests are advisory.
"""

from __future__ import annotations

import time
from abc import abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from k3d_ci.argocd import SYNCED, AppStatus, LiveApplication
from k3d_ci.config import ARGOCD_NAMESPACE, ROOT_APPLICATION, ValidateTimings
from k3d_ci.console import log, section
from k3d_ci.errors import ClusterError
from k3d_ci.repository import HomelabRepository
from k3d_ci.smoke import SmokeResult, SmokeTester
from k3d_ci.yamlio import YamlMapping

APPS_GLOB = "k8s/<apps|infra>/<category>/<unit>/application*.yaml"


class ApplicationSource(Protocol):
    @abstractmethod
    def list_applications(self, namespace: str) -> list[YamlMapping]:
        """Every Application in `namespace`, as plain JSON mappings."""


@dataclass(frozen=True)
class ValidationReport:
    """Everything the verdict was based on, so the summary always agrees with it."""

    ci_ref: str
    expected: tuple[str, ...]
    missing: tuple[str, ...]
    unexpected: tuple[str, ...]
    gated: Mapping[str, AppStatus]
    not_gated: Mapping[str, AppStatus]
    smoke: tuple[SmokeResult, ...]
    failures: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.failures


class Validator:
    def __init__(
        self,
        *,
        applications: ApplicationSource,
        repository: HomelabRepository,
        smoke_tester: SmokeTester | None,
        timings: ValidateTimings,
        ci_ref: str,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._applications = applications
        self._repository = repository
        self._smoke_tester = smoke_tester
        self._timings = timings
        self._ci_ref = ci_ref
        self._clock = clock
        self._sleep = sleep
        self._failures: list[str] = []

    def run(self) -> ValidationReport:
        self._failures = []
        expected = self._expected_children()
        missing = self._await_children(expected)
        unexpected = self._unexpected_children(expected)
        gated_names, not_gated_names = self._classify()
        gated = self._await_health(gated_names)
        not_gated = self._statuses(not_gated_names)
        smoke = self._smoke_tests()
        return ValidationReport(
            ci_ref=self._ci_ref,
            expected=tuple(expected),
            missing=tuple(missing),
            unexpected=tuple(unexpected),
            gated=gated,
            not_gated=not_gated,
            smoke=smoke,
            failures=tuple(self._failures),
        )

    def _expected_children(self) -> list[str]:
        with section(f"expected child Applications (from {APPS_GLOB}, minus expect: skip)"):
            expected = self._repository.expected_application_names()
            log.info("expected (%d): %s", len(expected), " ".join(expected) or "none")
            if not expected:
                self._fail(f"no Applications found under {APPS_GLOB}")
            return expected

    def _await_children(self, expected: Sequence[str]) -> list[str]:
        timeout = self._timings.appear_timeout
        with section(f"wait for root to create ALL expected children (timeout {timeout}s)"):
            deadline = self._clock() + timeout
            while True:
                live = self._live()
                root = live.get(ROOT_APPLICATION)
                root_sync = root.status.sync if root else "?"
                missing = [name for name in expected if name not in live]
                log.info("root sync=%s, missing %d/%d", root_sync, len(missing), len(expected))
                if root_sync == SYNCED and not missing:
                    log.info("root synced; all %d expected children present", len(expected))
                    return missing
                if self._clock() >= deadline:
                    absent = " ".join(missing) or "none"
                    self._fail(f"after {timeout}s root sync={root_sync}; missing: {absent}")
                    return missing
                self._sleep(self._timings.poll_interval)

    def _unexpected_children(self, expected: Sequence[str]) -> list[str]:
        known = set(expected)
        unexpected = [
            name for name in self._live() if name != ROOT_APPLICATION and name not in known
        ]
        if unexpected:
            self._fail(f"Applications not defined in {APPS_GLOB}: {' '.join(unexpected)}")
        return unexpected

    def _classify(self) -> tuple[list[str], list[str]]:
        with section("classify apps (gated vs expected-degraded)"):
            live = self._live().values()
            gated = [app.name for app in live if app.gated]
            not_gated = [app.name for app in live if not app.gated]
            log.info("gated (%d): %s", len(gated), " ".join(gated) or "none")
            log.info(
                "allowlisted/not gated (%d): %s", len(not_gated), " ".join(not_gated) or "none"
            )
            if not gated:
                self._fail("nothing to gate")
            return gated, not_gated

    def _await_health(self, gated: Sequence[str]) -> dict[str, AppStatus]:
        timings = self._timings
        statuses: dict[str, AppStatus] = {}
        with section(
            "wait for gated apps: Synced + Healthy, no *Error, last operation Succeeded — "
            f"{timings.stable_polls} consecutive polls (timeout {timings.health_timeout}s)"
        ):
            deadline = self._clock() + timings.health_timeout
            streak = 0
            while gated:
                statuses = self._statuses(gated)
                pending = [
                    f"{name}[{status}]" for name, status in statuses.items() if not status.passes
                ]
                if pending:
                    streak = 0
                    log.info("waiting (%d): %s", len(pending), " ".join(pending))
                else:
                    streak += 1
                    if streak >= timings.stable_polls:
                        log.info("all %d gated apps converged (%d polls)", len(gated), streak)
                        break
                    log.info("all gated apps pass (%d/%d polls)", streak, timings.stable_polls)
                if self._clock() >= deadline:
                    detail = " ".join(pending) or "none (stability window not reached)"
                    self._fail(f"not converged after {timings.health_timeout}s: {detail}")
                    break
                self._sleep(timings.poll_interval)
        return statuses

    def _smoke_tests(self) -> tuple[SmokeResult, ...]:
        if self._smoke_tester is None:
            return ()
        with section("smoke tests (ADVISORY — warn only, never fail the gate)"):
            return self._smoke_tester.run_all()

    def _statuses(self, names: Sequence[str]) -> dict[str, AppStatus]:
        live = self._live()
        return {
            name: live[name].status if name in live else AppStatus.unreachable() for name in names
        }

    def _live(self) -> dict[str, LiveApplication]:
        try:
            resources = self._applications.list_applications(ARGOCD_NAMESPACE)
        except ClusterError as error:
            log.info("could not list Applications (treated as none): %s", error)
            return {}
        applications = (LiveApplication.of(resource) for resource in resources)
        return {app.name: app for app in applications if app is not None}

    def _fail(self, message: str) -> None:
        log.error("FAIL: %s", message)
        self._failures.append(message)
