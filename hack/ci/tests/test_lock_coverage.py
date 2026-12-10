# pyright: basic
"""Every workflow that reads or changes the lab holds the HomeLab lock in R2.

The lock (`homelab-bootstrap state lock`, hack/bootstrap state_store.py) is what keeps a plan, an
apply, a cluster upgrade, a backup and a manual bootstrap run from overlapping. A new workflow
that touches the state or the cluster without it fails here, before it can race the others.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yaml"))

# Commands that read the state or act on the lab: a job running one of them must hold the lock.
NEEDS_LOCK = (
    "homelab-bootstrap state pull",
    "homelab-bootstrap state push",
    "homelab-bootstrap cluster-upgrade",
    "tofu apply",
    "tofu plan",
)
# Tools that take the lock themselves (tested in hack/backup/tests).
LOCKS_ITSELF = {"homelab-backup": ROOT / "hack/backup/src/homelab_backup/session.py"}


def jobs(path: Path):
    document = YAML(typ="safe").load(path.read_text())
    return (document.get("jobs") or {}).items()


def runs(job) -> list[tuple[str, str]]:
    """(run script, `if` condition) of every step, in order."""
    return [(str(step.get("run", "")), str(step.get("if", ""))) for step in job.get("steps", [])]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_jobs_that_touch_the_lab_take_the_lock_first_and_always_release_it(path):
    for name, job in jobs(path):
        steps = runs(job)
        first_use = next(
            (i for i, (run, _) in enumerate(steps) if any(c in run for c in NEEDS_LOCK)), None
        )
        if first_use is None:
            continue
        where = f"{path.name}:{name}"
        locks = [i for i, (run, _) in enumerate(steps) if "homelab-bootstrap state lock" in run]
        assert locks, f"{where} uses the state/cluster without taking the HomeLab lock"
        assert locks[0] < first_use, f"{where} takes the lock only after it already used the lab"
        unlocks = [
            i
            for i, (run, cond) in enumerate(steps)
            if "homelab-bootstrap state unlock" in run and "always()" in cond
        ]
        assert unlocks, f"{where} must release the lock in a step with `if: always() && ...`"
        assert unlocks[-1] > first_use


def test_the_workflow_scan_found_the_workflows_it_is_meant_to_guard():
    guarded = {
        path.name
        for path in WORKFLOWS
        if any(any(c in run for c in NEEDS_LOCK) for _, job in jobs(path) for run, _ in runs(job))
    }
    assert {"tofu-plan.yaml", "tofu-apply.yaml", "cluster-upgrade.yaml"} <= guarded


@pytest.mark.parametrize("tool", sorted(LOCKS_ITSELF))
def test_tools_that_lock_by_themselves_really_do(tool):
    users = [
        p.name for p in WORKFLOWS if any(tool in run for _, job in jobs(p) for run, _ in runs(job))
    ]
    assert users, f"no workflow runs {tool}: drop it from LOCKS_ITSELF"
    source = LOCKS_ITSELF[tool].read_text()
    assert "lock.lock()" in source and "unlock()" in source, f"{tool} no longer takes the lock"
