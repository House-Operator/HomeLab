"""Steps the tool will not do on its own: print exact commands, wait, then re-check.

A guided step is only ever shown when the check for its effect fails, so a re-run on a
correctly configured host asks for nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from homelab_bootstrap import console
from homelab_bootstrap.console import log
from homelab_bootstrap.errors import GuidedStepError

MAX_ATTEMPTS = 3


@dataclass
class Guide:
    interactive: bool
    plan_only: bool = False
    ask: Callable[[str], str] = field(default_factory=lambda: console.ask)

    def confirm(self, question: str) -> bool:
        if not self.interactive:
            return False
        return self.ask(f"{question} [y/N] ").strip().lower() in {"y", "yes"}

    def step(
        self,
        title: str,
        why: str,
        commands: Sequence[str],
        check: Callable[[], bool],
    ) -> bool:
        """Return True if a change was needed (and confirmed), False if already satisfied."""
        if check():
            log.info("ok: %s", title)
            return False
        console.show(f"\n--- ACTION REQUIRED: {title} ---\n{why}\n")
        console.show("\n".join(f"    {command}" for command in commands) + "\n")
        if self.plan_only:
            log.info("[plan] would wait for the operator")
            return True
        if not self.interactive:
            raise GuidedStepError(
                f"manual step required but the session is not interactive: {title}"
            )
        for _ in range(MAX_ATTEMPTS):
            answer = self.ask("Type 'done' once finished (or 'abort'): ").strip().lower()
            if answer == "abort":
                raise GuidedStepError(f"aborted by the operator at: {title}")
            if answer == "done" and check():
                log.info("ok: %s", title)
                return True
            log.info("The check for this step still fails; re-run the commands above.")
        raise GuidedStepError(f"step still not satisfied: {title}")
