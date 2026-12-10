# pyright: basic
"""ensure_latest_main against real throw-away git repositories."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from homelab_bootstrap import checkout
from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.guided import Guide
from homelab_bootstrap.proc import Runner

IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *IDENTITY, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    """(origin, clone): the clone is on main with one commit pushed."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    (clone / "a.txt").write_text("1")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "one")
    git(clone, "push", "-q", "origin", "HEAD:main")
    git(clone, "branch", "-q", "--set-upstream-to=origin/main", "main")
    return origin, clone


def push_from_elsewhere(origin: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    (other / "b.txt").write_text("2")
    git(other, "add", ".")
    git(other, "commit", "-q", "-m", "two")
    git(other, "push", "-q", "origin", "HEAD:main")


def run(clone: Path, answer: str = "n") -> None:
    guide = Guide(interactive=True, ask=lambda _q: answer)
    checkout.ensure_latest_main(Runner({"PATH": "/usr/bin:/bin:/opt/homebrew/bin"}), guide, clone)


def test_an_up_to_date_main_passes(repos: tuple[Path, Path]) -> None:
    run(repos[1])


def test_a_main_that_is_behind_is_fast_forwarded_and_the_run_stops(
    repos: tuple[Path, Path], tmp_path: Path
) -> None:
    origin, clone = repos
    push_from_elsewhere(origin, tmp_path)
    with pytest.raises(ConfigurationError, match="run the command again"):
        run(clone)
    assert (clone / "b.txt").exists()
    run(clone)  # now current


def test_another_branch_is_only_left_with_the_operators_consent(repos: tuple[Path, Path]) -> None:
    _, clone = repos
    git(clone, "switch", "-q", "-c", "feature")
    with pytest.raises(ConfigurationError, match="run it from main"):
        run(clone, answer="n")
    assert git(clone, "rev-parse", "--abbrev-ref", "HEAD") == "feature"
    run(clone, answer="y")
    assert git(clone, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_a_non_interactive_run_never_switches_branch(repos: tuple[Path, Path]) -> None:
    _, clone = repos
    git(clone, "switch", "-q", "-c", "feature")
    guide = Guide(interactive=False)
    with pytest.raises(ConfigurationError, match="run it from main"):
        checkout.ensure_latest_main(
            Runner({"PATH": "/usr/bin:/bin:/opt/homebrew/bin"}), guide, clone
        )


def test_unpushed_commits_on_main_are_refused(repos: tuple[Path, Path]) -> None:
    _, clone = repos
    (clone / "c.txt").write_text("3")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "local only")
    with pytest.raises(ConfigurationError, match="not on origin/main"):
        run(clone)


def test_edits_to_tracked_files_are_refused_but_untracked_files_are_fine(
    repos: tuple[Path, Path],
) -> None:
    _, clone = repos
    (clone / "scratch.yaml").write_text("untracked")
    run(clone)
    (clone / "a.txt").write_text("edited")
    with pytest.raises(ConfigurationError, match="uncommitted changes"):
        run(clone)


def test_an_unreachable_origin_stops_the_run(repos: tuple[Path, Path], tmp_path: Path) -> None:
    _, clone = repos
    git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    with pytest.raises(ConfigurationError, match="cannot fetch"):
        run(clone)
