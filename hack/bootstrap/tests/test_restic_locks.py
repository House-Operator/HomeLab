# pyright: basic
"""Stale restic locks left by an interrupted run must not block the cold start."""

from __future__ import annotations

from conftest import FakeRunner
from homelab_bootstrap import r2
from homelab_bootstrap.proc import Result


def _runner(*, locks_before: str, locks_after: str = "", plan: bool = False) -> FakeRunner:
    state = {"unlocked": False}

    def handler(tool, args, stdin, env) -> Result:
        del stdin, env
        if tool == "restic" and args[:2] == ("list", "locks"):
            return Result(0, locks_after if state["unlocked"] else locks_before, "")
        if tool == "restic" and args[0] == "unlock":
            state["unlocked"] = True
        return Result(0, "", "")

    runner = FakeRunner(handler=handler, environ={})
    runner.plan_only = plan
    return runner


def _restic(runner: FakeRunner) -> list[tuple[str, ...]]:
    return [tuple(c.args) for c in runner.calls if c.tool == "restic"]


def test_stale_locks_are_removed_without_remove_all(inputs) -> None:
    runner = _runner(locks_before="3f1c\n9ab2\n")
    r2.clear_stale_locks(runner, inputs, r2.REPO_APPS)
    calls = _restic(runner)
    assert ("unlock",) in calls
    assert all("--remove-all" not in args for args in calls)


def test_no_locks_means_no_unlock(inputs) -> None:
    runner = _runner(locks_before="")
    r2.clear_stale_locks(runner, inputs, r2.REPO_CLUSTER)
    assert ("unlock",) not in _restic(runner)


def test_plan_mode_only_reports(inputs) -> None:
    runner = _runner(locks_before="3f1c\n", plan=True)
    r2.clear_stale_locks(runner, inputs, r2.REPO_APPS)
    assert [c.args[0] for c in runner.calls if c.mutating] == []  # nothing is changed
    assert not any(args[0] == "unlock" for args in _restic(runner))


def test_live_lock_is_kept_and_not_an_error(inputs) -> None:
    runner = _runner(locks_before="live1\n", locks_after="live1\n")
    r2.clear_stale_locks(runner, inputs, r2.REPO_APPS)  # warns, does not raise


def test_reads_wait_for_short_lived_locks(inputs) -> None:
    runner = FakeRunner(handler=lambda *_: Result(0, "[]", ""), environ={})
    r2.has_snapshot(runner, inputs, r2.REPO_APPS, "app")
    assert all("--retry-lock" in args for args in _restic(runner))
