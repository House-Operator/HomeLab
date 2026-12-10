# pyright: basic
"""update_branch against real throw-away git repositories (a bare 'origin' in a temp dir)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import update_branch as ub

ENV = {**ub.IDENTITY, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}


def sh(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env={**__import__("os").environ, **ENV}, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", message)


@pytest.fixture
def world(tmp_path: Path):
    """origin (bare) + a dev clone with main and a feature branch pushed."""
    origin = tmp_path / "origin.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    dev = tmp_path / "dev"
    sh(tmp_path, "clone", "-q", str(origin), str(dev))
    commit(dev, "base.txt", "base\n", "base")
    commit(dev, "uv.lock", "lock v1\n", "lock")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    sh(dev, "switch", "-q", "-c", "feature")
    commit(dev, "feature.txt", "f\n", "feature")
    sh(dev, "push", "-q", "origin", "feature")
    sh(dev, "switch", "-q", "main")
    return origin, dev


def runner(tmp_path: Path, origin: Path) -> ub.Git:
    work = tmp_path / "work"
    work.mkdir()
    git = ub.Git(work, ENV)
    git.run("init", "-q")
    git.run("remote", "add", "origin", str(origin))
    return git


def head_of(origin: Path, branch: str) -> str:
    return sh(origin, "rev-parse", f"refs/heads/{branch}")


def test_an_up_to_date_branch_is_left_alone(world, tmp_path):
    origin, _ = world
    before = head_of(origin, "feature")
    out = ub.update_branch(runner(tmp_path, origin), "feature", before)
    assert out.status == "up-to-date"
    assert head_of(origin, "feature") == before


def test_a_clean_branch_gets_main_merged_and_pushed(world, tmp_path):
    origin, dev = world
    commit(dev, "other.txt", "o\n", "main moves")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    before = head_of(origin, "feature")
    out = ub.update_branch(runner(tmp_path, origin), "feature", before)
    assert out.status == "updated"
    after = head_of(origin, "feature")
    assert after != before
    assert sh(origin, "merge-base", "--is-ancestor", "refs/heads/main", after) == ""
    assert sh(origin, "log", "-1", "--format=%an", after) == "houseoperatorapp[bot]"


def conflicting_world(world, name: str):
    origin, dev = world
    sh(dev, "switch", "-q", "feature")
    commit(dev, name, "feature side\n", "feature edits")
    sh(dev, "push", "-q", "origin", "feature")
    sh(dev, "switch", "-q", "main")
    commit(dev, name, "main side\n", "main edits")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    return origin


def test_an_unsafe_conflict_changes_nothing_and_names_the_files(world, tmp_path):
    origin = conflicting_world(world, "base.txt")
    before = head_of(origin, "feature")
    out = ub.update_branch(runner(tmp_path, origin), "feature", before)
    assert out.status == "conflicts"
    assert out.conflicts == ("base.txt",)
    assert "`base.txt`" in out.message
    assert head_of(origin, "feature") == before


def test_a_generated_file_conflict_is_regenerated(world, tmp_path):
    origin = conflicting_world(world, "uv.lock")
    seen = []

    def fake_regenerate(git):
        git.run("checkout", "origin/main", "--", "uv.lock")
        (git.directory / "uv.lock").write_text("regenerated\n")
        seen.append(True)

    before = head_of(origin, "feature")
    out = ub.update_branch(
        runner(tmp_path, origin), "feature", before, rules={"uv.lock": fake_regenerate}
    )
    assert out.status == "updated" and seen
    after = head_of(origin, "feature")
    assert sh(origin, "show", f"{after}:uv.lock") == "regenerated"
    assert "Automatically regenerated: uv.lock" in sh(origin, "log", "-1", "--format=%B", after)


def test_one_unsafe_file_blocks_the_automatic_fixes_of_the_others(world, tmp_path):
    origin, dev = world
    sh(dev, "switch", "-q", "feature")
    commit(dev, "uv.lock", "feature lock\n", "f lock")
    commit(dev, "base.txt", "feature base\n", "f base")
    sh(dev, "push", "-q", "origin", "feature")
    sh(dev, "switch", "-q", "main")
    commit(dev, "uv.lock", "main lock\n", "m lock")
    commit(dev, "base.txt", "main base\n", "m base")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    before = head_of(origin, "feature")
    out = ub.update_branch(
        runner(tmp_path, origin), "feature", before, rules={"uv.lock": lambda g: None}
    )
    assert out.status == "conflicts"
    assert out.conflicts == ("base.txt", "uv.lock")
    assert "(auto-fixable)" in out.message
    assert head_of(origin, "feature") == before


def test_a_failing_automatic_fix_leaves_the_branch_untouched(world, tmp_path):
    origin = conflicting_world(world, "uv.lock")

    def broken(_git):
        raise ub.UpdateError("uv lock failed: no network")

    before = head_of(origin, "feature")
    out = ub.update_branch(runner(tmp_path, origin), "feature", before, rules={"uv.lock": broken})
    assert out.status == "conflicts" and "no network" in out.message
    assert head_of(origin, "feature") == before


def test_a_branch_that_moved_since_the_request_is_not_touched(world, tmp_path):
    origin, dev = world
    stale = head_of(origin, "feature")
    sh(dev, "switch", "-q", "feature")
    commit(dev, "late.txt", "late\n", "pushed meanwhile")
    sh(dev, "push", "-q", "origin", "feature")
    moved = head_of(origin, "feature")
    out = ub.update_branch(runner(tmp_path, origin), "feature", stale)
    assert out.status == "failed" and "moved" in out.message
    assert head_of(origin, "feature") == moved


@pytest.mark.parametrize("branch", ["-x", "a b", "feat/../x", "", ";rm"])
def test_unacceptable_branch_names_are_refused(branch):
    with pytest.raises(ub.UpdateError):
        ub.validate(branch, "a" * 40)


def test_the_token_reaches_git_only_as_an_environment_header():
    env = ub.auth_env("ghs_secrettoken")
    assert "ghs_secrettoken" not in " ".join(env)
    assert "ghs_secrettoken" not in "".join(env.values())  # base64-encoded in the header
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"


def test_the_outcome_is_written_for_the_workflow(tmp_path, monkeypatch):
    target = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(target))
    ub.write_output(ub.Outcome("updated", "line one\nline two"))
    text = target.read_text()
    assert text.startswith("status=updated\nmessage<<EOF_")
    assert "line one\nline two" in text
