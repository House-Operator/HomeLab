# pyright: basic
"""`/rebase` routing, and the workflow contract that makes it work at all."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import github as gh
import rebase_command as rc

REPO = "House-Operator/HomeLab"
ROOT = Path(__file__).resolve().parents[3]
SHA = "a" * 40


class Recorder:
    def __init__(self, pull):
        self.pull, self.calls = pull, []

    def request(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        return self.pull if method == "GET" else {}


def pull(*, state="open", author=rc.OWNER_ID, repo=REPO, base="main", ref="feat/x"):
    return {
        "state": state,
        "user": {"id": author},
        "head": {"sha": SHA, "ref": ref, "repo": {"full_name": repo}},
        "base": {"ref": base},
    }


def run(**kwargs):
    recorder = Recorder(pull(**kwargs))
    code = rc.main({"GH_REPO": REPO, "PR": "7", "GH_TOKEN": "t"}, gh.GitHubClient(recorder, REPO))
    return code, recorder.calls


def test_the_owners_pr_dispatches_update_branch_with_the_pr_number():
    code, calls = run()
    assert code == 0
    dispatch = calls[1]
    assert dispatch == (
        "POST",
        f"/repos/{REPO}/actions/workflows/update-branch.yaml/dispatches",
        {"ref": "main", "inputs": {"pr": "7"}},
    )
    assert calls[2][1] == f"/repos/{REPO}/issues/7/comments"


def test_a_renovate_pr_dispatches_renovate_even_though_it_may_conflict():
    code, calls = run(author=rc.RENOVATE_ID, ref="renovate/minor-1.37-kubernetes-minor")
    assert code == 0
    assert calls[1][1].endswith("/workflows/renovate.yaml/dispatches")
    assert calls[1][2] == {"ref": "main", "inputs": {}}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"state": "closed"},
        {"repo": "evil/fork"},
        {"base": "dev"},
        {"author": 5},
        {"author": rc.RENOVATE_ID, "ref": "not-renovate/x"},
    ],
)
def test_everything_else_only_gets_an_explanation(kwargs):
    code, calls = run(**kwargs)
    assert code == 0
    assert [c[0] for c in calls] == ["GET", "POST"]  # no dispatch
    assert calls[1][1].endswith("/issues/7/comments")


def test_a_bad_pr_number_fails_without_any_call(capsys):
    recorder = Recorder(pull())
    code = rc.main({"GH_REPO": REPO, "PR": "7;x", "GH_TOKEN": "t"}, gh.GitHubClient(recorder, REPO))
    assert code == 1 and recorder.calls == []
    assert "::error::" in capsys.readouterr().out


@pytest.mark.parametrize("workflow", ["../x.yaml", "a b.yaml", "update-branch.yml", "x/y.yaml", ""])
def test_only_plain_workflow_file_names_can_be_dispatched(workflow):
    client = gh.GitHubClient(Recorder(pull()), REPO)
    with pytest.raises(gh.GitHubError):
        client.dispatch(workflow, "main")


def test_the_ref_must_be_a_plain_branch():
    with pytest.raises(gh.GitHubError):
        gh.GitHubClient(Recorder(pull()), REPO).dispatch("renovate.yaml", "--evil")


# ── the contract that was broken before: the runner hook refuses PR comments ─────────────


def triggers(path: Path) -> set[str]:
    document = YAML(typ="safe").load(path.read_text())
    on = document.get("on", document.get(True))  # YAML 1.1 reads a bare `on` as True
    return set(on if isinstance(on, (dict, list)) else [on])


def runs_on(path: Path) -> list[str]:
    document = YAML(typ="safe").load(path.read_text())
    labels: list[str] = []
    for job in document["jobs"].values():
        value = job.get("runs-on", [])
        labels += [value] if isinstance(value, str) else [str(v) for v in value]
    return labels


@pytest.mark.parametrize(
    "path", sorted((ROOT / ".github/workflows").glob("*.yaml")), ids=lambda p: p.name
)
def test_no_self_hosted_job_is_triggered_by_a_comment(path):
    """scripts/runner-job-started-hook.sh refuses issue_comment on a PR for self-hosted jobs."""
    if "issue_comment" in triggers(path):
        assert "self-hosted" not in runs_on(path), f"{path.name} can never start: hook refuses it"
