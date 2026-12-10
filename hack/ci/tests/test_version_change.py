# pyright: basic
"""Deciding whether a push changed the Talos / Kubernetes version."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import version_change as vc
from gitcli import Git, GitError

BEFORE = "a" * 40
TFVARS = """
cluster = {{
  # renovate: datasource=github-releases depName=siderolabs/talos
  talos_version = "{talos}" # latest stable
  kubernetes_version  =  "{k8s}"   # ONE minor per upgrade
  cilium_version = "1.20.5"
}}
"""


def tfvars(talos="v1.14.8", k8s="v1.35.12"):
    return TFVARS.format(talos=talos, k8s=k8s)


class FakeSource:
    def __init__(self, files, fetchable=True):
        self.files, self.fetchable, self.fetched = files, fetchable, []

    def fetch(self, revision):
        self.fetched.append(revision)
        return self.fetchable

    def read(self, revision, path):  # noqa: ARG002
        return self.files.get(revision)


def decide(files, event="push", before=BEFORE, fetchable=True):
    source = FakeSource(files, fetchable)
    return vc.ChangeDetector(source, "tfvars").decide(event, before, "HEAD"), source


def test_a_kubernetes_bump_needs_an_upgrade_and_says_which():
    decision, _ = decide({BEFORE: tfvars(), "HEAD": tfvars(k8s="v1.36.8")})
    assert decision.upgrade
    assert "kubernetes_version v1.35.12 -> v1.36.8" in decision.reason
    assert "talos_version" not in decision.reason


def test_a_talos_bump_needs_an_upgrade():
    decision, _ = decide({BEFORE: tfvars(), "HEAD": tfvars(talos="v1.14.9")})
    assert decision.upgrade and "talos_version v1.14.8 -> v1.14.9" in decision.reason


def test_comment_and_whitespace_edits_need_no_upgrade():
    realigned = tfvars().replace("  =  ", " = ").replace("# latest stable", "# changed comment")
    decision, _ = decide({BEFORE: tfvars(), "HEAD": realigned})
    assert not decision.upgrade


def test_an_unrelated_push_needs_no_upgrade():
    decision, _ = decide({BEFORE: tfvars(), "HEAD": tfvars()})
    assert not decision.upgrade


@pytest.mark.parametrize("event", ["workflow_dispatch", "", "schedule"])
def test_anything_but_a_push_always_upgrades(event):
    decision, source = decide({}, event=event)
    assert decision.upgrade and not source.fetched


@pytest.mark.parametrize("before", ["", "0" * 40, "not-a-sha", "../etc", "A" * 40])
def test_no_usable_previous_commit_upgrades(before):
    decision, source = decide({}, before=before)
    assert decision.upgrade and not source.fetched


def test_an_unfetchable_previous_commit_upgrades():
    decision, _ = decide({"HEAD": tfvars()}, fetchable=False)
    assert decision.upgrade and "cannot be fetched" in decision.reason


@pytest.mark.parametrize(
    "files", [{"HEAD": tfvars()}, {BEFORE: tfvars()}, {BEFORE: "x = 1", "HEAD": tfvars()}]
)
def test_a_missing_or_version_less_file_upgrades(files):
    decision, _ = decide(files)
    assert decision.upgrade and "cannot compare" in decision.reason


def test_the_version_file_ignores_comments_and_reads_both_keys():
    parsed = vc.VersionFile(
        '# talos_version = "v0"\n  talos_version = "v1" # c\nkubernetes_version="v2"'
    )
    assert parsed.versions == {"talos_version": "v1", "kubernetes_version": "v2"}
    assert parsed.complete()
    assert not vc.VersionFile('talos_version = "v1"').complete()


# ── against real git: the incident (two commits in one push, bump first) ─────────────────

ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}  # fmt: skip


def sh(cwd, *args):
    done = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env={**os.environ, **ENV}, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout.strip()


@pytest.fixture
def pushed(tmp_path):
    origin = tmp_path / "origin.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    dev = tmp_path / "dev"
    sh(tmp_path, "clone", "-q", str(origin), str(dev))
    (dev / "tf").mkdir()
    (dev / "tf/vars").write_text(tfvars())
    sh(dev, "add", "-A")
    sh(dev, "commit", "-q", "-m", "base")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    before = sh(dev, "rev-parse", "HEAD")
    (dev / "tf/vars").write_text(tfvars(k8s="v1.36.8"))
    sh(dev, "commit", "-qam", "bump kubernetes")
    (dev / "other.txt").write_text("argo-cd chart\n")
    sh(dev, "add", "-A")
    sh(dev, "commit", "-q", "-m", "unrelated, merged right after")
    sh(dev, "push", "-q", "origin", "HEAD:main")
    runner = tmp_path / "runner"  # what actions/checkout makes: a shallow clone of the new head
    sh(tmp_path, "clone", "-q", "--depth=1", f"file://{origin}", str(runner))
    return before, runner


def test_a_bump_in_an_earlier_commit_of_the_same_push_is_found(pushed):
    before, runner = pushed
    detector = vc.ChangeDetector(vc.GitSource(Git(runner, ENV)), "tf/vars")
    decision = detector.decide("push", before)
    assert decision.upgrade and "v1.35.12 -> v1.36.8" in decision.reason


def test_git_errors_surface_as_git_error(tmp_path):
    with pytest.raises(GitError):
        Git(tmp_path, ENV).run("rev-parse", "HEAD")


def test_main_writes_the_output_and_never_fails(tmp_path, monkeypatch):
    target = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(target))
    monkeypatch.setenv("EVENT_NAME", "workflow_dispatch")
    monkeypatch.chdir(tmp_path)
    assert vc.main() == 0
    assert target.read_text() == "upgrade=true\n"


def test_main_upgrades_when_git_itself_fails(tmp_path, monkeypatch, capsys):
    target = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(target))
    monkeypatch.setenv("EVENT_NAME", "push")
    monkeypatch.setenv("BEFORE", "b" * 40)
    monkeypatch.chdir(tmp_path)  # not a repository: fetch fails -> unfetchable -> upgrade
    assert vc.main() == 0
    assert target.read_text() == "upgrade=true\n"
