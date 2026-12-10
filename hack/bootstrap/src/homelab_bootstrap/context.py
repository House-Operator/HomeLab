"""Everything a phase needs, in one place (and the single seam tests replace)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import SecretStr

from homelab_bootstrap.guided import Guide
from homelab_bootstrap.inputs import Inputs
from homelab_bootstrap.proc import Runner
from homelab_bootstrap.ssh import Shell
from homelab_bootstrap.state_store import StateStore


@dataclass
class Context:
    inputs: Inputs
    runner: Runner
    shell: Shell
    guide: Guide
    workdir: Path  # 0700, holds only short-lived material
    repo: Path  # the HomeLab checkout the tool runs from
    allow_destructive: frozenset[str] = frozenset()
    # Values discovered during the run that live only in memory (never logged, never on disk).
    api_token: SecretStr | None = None
    created_api_token: bool = False
    agent_socket: Path | None = None
    kubeconfig: Path | None = None
    # The R2 lock this whole run holds (None in plan mode); phases that lock again nest inside it.
    store: StateStore | None = None
    facts: dict[str, str] = field(default_factory=dict[str, str])

    @property
    def plan_only(self) -> bool:
        return self.runner.plan_only

    def destructive_allowed(self, name: str) -> bool:
        return name in self.allow_destructive and self.guide.interactive
