# pyright: basic
"""BranchUpdater against real throw-away git repositories (a bare 'origin' in a temp dir)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import update_branch as ub
from gitcli import Git
from report import Sanitizer

ENV = {**ub.IDENTITY, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
URL = "https://github.com/House-Operator/HomeLab.git"


def sh(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env={**os.environ, **ENV}, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", message)


class FakeRule:
    """A rule that 'regenerates' its file, or fails on demand."""

    def __init__(self, path="uv.lock", fail=None):
        self.path, self.fail, self.calls = path, fail, 0

    def resolve(self, git):
        self.calls += 1
        if self.fail:
            raise ub.UpdateError(self.fail)
        git.run("checkout", "origin/main", "--", self.path)
        (git.directory / self.path).write_text("regenerated\n")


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


class FakeApi:
    """GitHub's update-branch endpoint: succeeds, or raises like a 422 conflict."""

    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    def update_branch(self, number, expected_head):
        self.calls.append((number, expected_head))
        if self.fail:
            raise ub.GitHubError("PUT /pulls/7/update-branch -> HTTP 422")


def updater(
    tmp_path: Path, origin: Path, *rules, sanitizer=None, strategies=None, api=None
) -> ub.BranchUpdater:
    work = tmp_path / "work"
    work.mkdir()
    git = Git(work, ENV)
    git.run("init", "-q")
    git.run("remote", "add", "origin", str(origin))
    extra = {} if strategies is None else {"strategies": strategies}
    if api is not None:
        extra.update(api=api, pr=7)
    return ub.BranchUpdater(git, sanitizer or Sanitizer(), rules, **extra)


def request(origin: Path, branch: str, head: str) -> ub.UpdateRequest:
    return ub.UpdateRequest(branch, head, URL)


def head_of(origin: Path, branch: str) -> str:
    return sh(origin, "rev-parse", f"refs/heads/{branch}")


def update(
    tmp_path, origin, *rules, branch="feature", head=None, sanitizer=None, strategies=None, api=None
):
    head = head or head_of(origin, branch)
    built = updater(tmp_path, origin, *rules, sanitizer=sanitizer, strategies=strategies, api=api)
    return built.update(request(origin, branch, head))


def conflicting(world, name: str):
    origin, dev = world
    sh(dev, "switch", "-q", "feature")
    commit(dev, name, "feature side\n", "feature edits")
    sh(dev, "push", "-q", "origin", "feature")
    sh(dev, "switch", "-q", "main")
    commit(dev, name, "main side\n", "main edits")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    return origin


# ── outcomes ─────────────────────────────────────────────────────────────────────────────


def test_an_up_to_date_branch_is_left_alone(world, tmp_path):
    origin, _ = world
    before = head_of(origin, "feature")
    assert update(tmp_path, origin).status == "up-to-date"
    assert head_of(origin, "feature") == before


def test_a_clean_branch_gets_main_merged_and_pushed(world, tmp_path):
    origin, dev = world
    commit(dev, "other.txt", "o\n", "main moves")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    before = head_of(origin, "feature")
    assert update(tmp_path, origin).status == "updated"
    after = head_of(origin, "feature")
    assert after != before
    sh(origin, "merge-base", "--is-ancestor", "refs/heads/main", after)
    assert sh(origin, "log", "-1", "--format=%an", after) == "houseoperatorapp[bot]"


def test_a_clean_merge_is_made_by_github_so_the_commit_is_signed(world, tmp_path):
    origin, dev = world
    commit(dev, "other.txt", "o\n", "main moves")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    before, api = head_of(origin, "feature"), FakeApi()
    out = update(tmp_path, origin, api=api)
    assert out.status == "updated" and "signed merge commit" in out.message
    assert api.calls == [(7, before)], "the validated head is the expected head"
    assert head_of(origin, "feature") == before, "nothing is pushed from here"


def test_when_github_refuses_the_local_merge_decides(world, tmp_path):
    origin, dev = world
    commit(dev, "other.txt", "o\n", "main moves")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    before, api = head_of(origin, "feature"), FakeApi(fail=True)
    assert update(tmp_path, origin, api=api).status == "updated"
    assert api.calls and head_of(origin, "feature") != before


def test_a_conflict_is_still_reported_after_github_refused(world, tmp_path):
    origin = conflicting(world, "base.txt")
    before, api = head_of(origin, "feature"), FakeApi(fail=True)
    out = update(tmp_path, origin, FakeRule(), api=api)
    assert out.status == "conflicts" and head_of(origin, "feature") == before


def test_an_up_to_date_branch_never_calls_the_api(world, tmp_path):
    origin, _ = world
    api = FakeApi()
    assert update(tmp_path, origin, api=api).status == "up-to-date" and api.calls == []


def test_an_unsafe_conflict_changes_nothing_and_names_the_files(world, tmp_path):
    origin = conflicting(world, "base.txt")
    before = head_of(origin, "feature")
    out = update(tmp_path, origin, FakeRule())
    assert out.status == "conflicts"
    assert out.conflicts == ("base.txt",)
    assert "`base.txt`" in out.message
    assert head_of(origin, "feature") == before


def test_a_real_conflict_survives_every_diff_algorithm_and_changes_nothing(world, tmp_path):
    origin = conflicting(world, "base.txt")
    before = head_of(origin, "feature")
    out = update(tmp_path, origin, FakeRule(), strategies=("histogram", "patience"))
    assert out.status == "conflicts" and out.conflicts == ("base.txt",)
    assert head_of(origin, "feature") == before


def test_a_conflict_that_another_diff_algorithm_merges_is_published_and_said_so(world, tmp_path):
    origin = conflicting(world, "base.txt")
    # "ours" stands in for an algorithm that merges cleanly: it proves the retry and the report, not git's merge.
    out = update(tmp_path, origin, FakeRule(), strategies=("ours",))
    assert out.status == "updated" and "ours diff algorithm" in out.message
    after = head_of(origin, "feature")
    assert "Conflicts resolved by merging with the ours diff algorithm" in sh(
        origin, "log", "-1", "--format=%B", after
    )
    sh(origin, "merge-base", "--is-ancestor", "refs/heads/main", after)


def test_a_generated_file_conflict_is_regenerated(world, tmp_path):
    origin = conflicting(world, "uv.lock")
    rule = FakeRule()
    assert update(tmp_path, origin, rule).status == "updated"
    assert rule.calls == 1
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
    before, rule = head_of(origin, "feature"), FakeRule()
    out = update(tmp_path, origin, rule)
    assert out.status == "conflicts" and out.conflicts == ("base.txt", "uv.lock")
    assert "(auto-fixable)" in out.message
    assert rule.calls == 0
    assert head_of(origin, "feature") == before


def test_a_failing_automatic_fix_leaves_the_branch_untouched(world, tmp_path):
    origin = conflicting(world, "uv.lock")
    before = head_of(origin, "feature")
    out = update(tmp_path, origin, FakeRule(fail="uv lock failed: no network"))
    assert out.status == "conflicts" and "no network" in out.message
    assert head_of(origin, "feature") == before


def test_a_branch_that_moved_since_the_request_is_not_touched(world, tmp_path):
    origin, dev = world
    stale = head_of(origin, "feature")
    sh(dev, "switch", "-q", "feature")
    commit(dev, "late.txt", "late\n", "pushed meanwhile")
    sh(dev, "push", "-q", "origin", "feature")
    moved = head_of(origin, "feature")
    out = update(tmp_path, origin, head=stale)
    assert out.status == "failed" and "moved" in out.message
    assert head_of(origin, "feature") == moved


# ── injection and leaks (OWASP A03 / A09) ────────────────────────────────────────────────


def test_hostile_file_names_cannot_inject_commands_markdown_or_mentions(world, tmp_path):
    origin, dev = world
    evil = "x`@owner\n::add-mask::secret"
    sh(dev, "switch", "-q", "feature")
    commit(dev, evil, "feature\n", "feature adds a hostile name")
    sh(dev, "push", "-q", "origin", "feature")
    sh(dev, "switch", "-q", "main")
    commit(dev, evil, "main\n", "main adds the same name")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    out = update(tmp_path, origin)
    assert out.status == "conflicts"
    assert "\n::" not in out.message
    assert "x'@owner" in out.message  # backtick neutralised, inside a code span
    assert out.message.count("`") % 2 == 0


def test_a_long_conflict_list_is_truncated(world, tmp_path):
    origin, dev = world
    names = [f"f{i:02d}.txt" for i in range(ub.MAX_LISTED_FILES + 5)]
    sh(dev, "switch", "-q", "feature")
    for name in names:
        (dev / name).write_text("feature\n")
    sh(dev, "add", "-A")
    sh(dev, "commit", "-q", "-m", "many")
    sh(dev, "push", "-q", "origin", "feature")
    sh(dev, "switch", "-q", "main")
    for name in names:
        (dev / name).write_text("main\n")
    sh(dev, "add", "-A")
    sh(dev, "commit", "-q", "-m", "many too")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    out = update(tmp_path, origin)
    assert len(out.conflicts) == len(names)
    assert "… and 5 more" in out.message


def test_git_errors_never_echo_the_token(world, tmp_path):
    origin, _ = world
    token = "ghs_super-secret-token-value"  # noqa: S105
    sanitizer = Sanitizer([token])
    out = update(tmp_path, origin, sanitizer=sanitizer)
    assert out.status == "up-to-date"
    assert sanitizer.line(f"remote: bad credentials {token}") == "remote: bad credentials ***"


def test_the_token_and_its_base64_form_are_masked_everywhere(capsys):
    credentials = ub.Credentials("ghs_secrettoken123")
    sanitizer = Sanitizer(credentials.secrets())
    for secret in credentials.secrets():
        assert secret not in sanitizer.line(f"git said {secret}")
    assert sanitizer.line(credentials.header()) == "AUTHORIZATION: basic ***"
    assert "ghs_secrettoken123" not in "".join(credentials.environment().values())
    assert "ghs_secrettoken123" not in repr(credentials)
    assert capsys.readouterr().out == ""  # nothing is ever echoed, not even to mask it


class RecordingGit:
    """Just enough of Git for UvLockRule: it only has to run `checkout`."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.calls: list[tuple[str, ...]] = []

    def run(self, *args: str, check: bool = True):  # noqa: ARG002
        self.calls.append(args)


def test_the_uv_rule_runs_without_the_token_or_the_runner_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "ghs_must_not_reach_uv")
    monkeypatch.setenv("SOME_RUNNER_SECRET", "nope")
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(argv=tuple(argv), env=kwargs["env"], timeout=kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(ub.subprocess, "run", fake_run)
    git = RecordingGit(tmp_path)
    ub.UvLockRule().resolve(git)  # type: ignore[arg-type]
    assert git.calls == [("checkout", "origin/main", "--", "uv.lock")]
    assert seen["argv"] == ("uv", "lock", "--no-build")
    assert "GH_TOKEN" not in seen["env"] and "SOME_RUNNER_SECRET" not in seen["env"]
    assert seen["timeout"] > 0


def test_a_failing_uv_is_reported_without_a_traceback(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ub.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 2, "", "no\nnetwork"),
    )
    with pytest.raises(ub.UpdateError, match="uv lock failed: no network"):
        ub.UvLockRule().resolve(RecordingGit(tmp_path))  # type: ignore[arg-type]


# ── request validation ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("branch", ["-x", "a b", "feat/../x", "", ";rm", "é", "a\nb"])
def test_unacceptable_branch_names_are_refused(branch):
    with pytest.raises(ub.UpdateError):
        ub.UpdateRequest(branch, "a" * 40, URL)


@pytest.mark.parametrize("head", ["", "abc", "A" * 40, "g" * 40, "a" * 41])
def test_unacceptable_commit_ids_are_refused(head):
    with pytest.raises(ub.UpdateError):
        ub.UpdateRequest("feature", head, URL)


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/o/r.git",
        "https://evil.example/o/r.git",
        "https://user:pw@github.com/o/r.git",
        "https://github.com/o/r",
        "https://github.com/o/r.git?x=1",
        "https://github.com/o/r.git#frag",
        "https://github.com/o/r/extra.git",
        "file:///tmp/x.git",
        "git@github.com:o/r.git",
    ],
)
def test_the_remote_must_be_a_plain_github_https_url(url):
    with pytest.raises(ub.UpdateError):
        ub.UpdateRequest("feature", "a" * 40, url)


def test_a_valid_request_is_accepted_and_read_from_the_environment():
    env = {"BRANCH": "feat/x", "EXPECTED_HEAD": "b" * 40, "REPO_URL": URL}
    assert ub.UpdateRequest.from_environment(env) == ub.UpdateRequest("feat/x", "b" * 40, URL)
    with pytest.raises(ub.UpdateError, match="BRANCH"):
        ub.UpdateRequest.from_environment({})


def test_a_missing_token_is_refused():
    with pytest.raises(ub.UpdateError):
        ub.Credentials("")


# ── the entry point ──────────────────────────────────────────────────────────────────────


def test_main_reports_an_invalid_request_without_raising(tmp_path, capsys):
    target = tmp_path / "out"
    env = {"GH_TOKEN": "ghs_x_token", "BRANCH": "-bad", "EXPECTED_HEAD": "a" * 40, "REPO_URL": URL}
    os.environ["GITHUB_OUTPUT"] = str(target)
    try:
        assert ub.main(env) == 1
    finally:
        del os.environ["GITHUB_OUTPUT"]
    text = target.read_text()
    assert text.startswith("status=failed\nmessage<<EOF_")
    assert "ghs_x_token" not in text + capsys.readouterr().out
