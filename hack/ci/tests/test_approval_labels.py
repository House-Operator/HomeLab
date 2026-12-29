# pyright: basic
"""approval_labels: which approval label a pull request should carry."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import approval_labels as al
import github as gh

REPO = "House-Operator/HomeLab"
HEAD, OLD = "a" * 40, "b" * 40


def pr(author=364831651, ref="renovate/x", *, repo=REPO, sha=HEAD, number=5, state="open"):
    return gh.PullRequest(number, state, author, sha, ref, repo, "main")


def review(state="APPROVED", sha=HEAD, user=20031065, login="ogizhelev"):
    return gh.Review(user, login, state, sha)


def test_an_owner_pr_needs_no_approval():
    assert al.wanted_labels(pr(author=20031065, ref="feat/x"), [], REPO) == al.Wanted(al.NOT_NEEDED)


@pytest.mark.parametrize(
    ("kwargs", "reviews"),
    [
        ({"author": 1, "ref": "renovate/x"}, []),  # somebody else
        ({"ref": "feat/x"}, []),  # Renovate's id on a branch Renovate does not use
        ({"author": 49699333, "ref": "renovate/x"}, []),
        ({"repo": "evil/fork"}, []),
    ],
)
def test_other_prs_are_left_alone(kwargs, reviews):
    assert al.wanted_labels(pr(**kwargs), reviews, REPO) is None


def test_no_review_means_approval_is_required():
    assert al.wanted_labels(pr(), [], REPO) == al.Wanted(al.REQUIRED)


def test_a_comment_or_a_stranger_does_not_approve():
    reviews = [review("COMMENTED"), review("APPROVED", user=7, login="someone")]
    assert al.wanted_labels(pr(), reviews, REPO) == al.Wanted(al.REQUIRED)


def test_the_owners_approval_of_the_head_is_granted_and_names_who():
    wanted = al.wanted_labels(pr(), [review()], REPO)
    assert wanted == al.Wanted(al.GRANTED, "ogizhelev")
    assert wanted
    assert wanted.labels == {"approval/granted", "approved-by/ogizhelev"}


def test_a_new_commit_makes_the_approval_outdated():
    assert al.wanted_labels(pr(), [review(sha=OLD)], REPO) == al.Wanted(al.OUTDATED)


@pytest.mark.parametrize("state", ["CHANGES_REQUESTED", "DISMISSED"])
def test_the_latest_decision_wins(state):
    reviews = [review("APPROVED"), review(state)]
    assert al.wanted_labels(pr(), reviews, REPO) == al.Wanted(al.REQUIRED)
    again = al.wanted_labels(pr(), [review(state), review("APPROVED")], REPO)
    assert again
    assert again.state == al.GRANTED


def test_a_dependabot_pr_is_covered_too():
    assert al.wanted_labels(pr(49699333, "dependabot/a/b"), [], REPO) == al.Wanted(al.REQUIRED)


def test_an_odd_login_never_becomes_a_label_name():
    wanted = al.wanted_labels(pr(), [review(login="x y/../z")], REPO)
    assert wanted == al.Wanted(al.GRANTED, "owner")


class Api:
    def __init__(self, labels, pulls=None, reviews=None, queued=(), failed=None):
        self.labels, self.calls = set(labels), []
        self.pulls = pulls or {}
        self.reviews = reviews or {}
        self.queued = set(queued)
        self.failed = failed or {}  # PR number -> names of failed checks

    def request(self, method, path, payload=None):  # noqa: PLR0911
        self.calls.append((method, path, payload))
        if method == "POST" and path == "/graphql":
            assert payload
            number = payload["variables"]["number"]
            queued = number in self.queued
            return {"data": {"repository": {"pullRequest": {"isInMergeQueue": queued}}}}
        if method == "GET" and "/check-runs" in path:
            sha = path.split("/commits/")[1].split("/")[0]
            number = next(n for n, p in self.pulls.items() if p.head_sha == sha)
            runs = [{"name": n, "conclusion": "failure"} for n in self.failed.get(number, [])]
            runs += [
                {"name": "cancelled one", "conclusion": "cancelled"},
                {"name": "fine", "conclusion": "success"},
            ]
            return {"check_runs": runs}
        if method == "GET" and path.endswith("/labels?per_page=100"):
            return [{"name": n} for n in sorted(self.labels)]
        if method == "GET" and "/reviews" in path:
            number = int(path.split("/pulls/")[1].split("/")[0])
            return [
                {
                    "user": {"id": r.user_id, "login": r.login},
                    "state": r.state,
                    "commit_id": r.commit_id,
                }
                for r in self.reviews.get(number, [])
            ]
        if method == "GET" and "/pulls?state=open" in path:
            return [{"number": n} for n in self.pulls]
        if method == "GET" and "/pulls/" in path:
            number = int(path.rsplit("/", 1)[1])
            p = self.pulls[number]
            return {
                "state": p.state,
                "user": {"id": p.author_id},
                "head": {"sha": p.head_sha, "ref": p.head_ref, "repo": {"full_name": p.head_repo}},
                "base": {"ref": "main"},
            }
        return {}


def run(api, **env):
    client = gh.GitHubClient(api, REPO)
    return al.main({"GH_REPO": REPO, "GH_TOKEN": "t", **env}, client)


def written(api):
    return [
        (m, p.rsplit("/", 1)[-1], d)
        for m, p, d in api.calls
        if m in ("POST", "DELETE") and p != "/graphql"
    ]


def test_apply_swaps_the_stale_labels_and_keeps_unrelated_ones():
    api = Api(
        {"dependencies", "approval/required", "approved-by/old"},
        {5: pr()},
        {5: [review()]},
    )
    assert run(api, PR="5") == 0
    removed = {name for m, name, _ in written(api) if m == "DELETE"}
    added = {d["labels"][0] for m, _, d in written(api) if m == "POST" and d and "labels" in d}
    assert removed == {"approval%2Frequired", "approved-by%2Fold"}
    assert added == {"approval/granted", "approved-by/ogizhelev", "queue/not-queued"}
    assert "dependencies" not in str(removed)


def test_nothing_is_written_when_the_labels_are_right():
    api = Api(
        {"approval/granted", "approved-by/ogizhelev", "queue/in-queue", "failing/tofu"},
        {5: pr()},
        {5: [review()]},
        queued={5},
        failed={5: ["tofu"]},
    )
    assert run(api, PR="5") == 0
    assert written(api) == []


def test_a_sweep_covers_every_open_pr_and_skips_closed_and_foreign_ones():
    api = Api(
        set(),
        {5: pr(number=5), 6: pr(author=20031065, ref="f", number=6), 7: pr(author=1, number=7)},
        {5: [review(sha=OLD)]},
    )
    assert run(api) == 0
    added = [d["labels"][0] for m, _, d in written(api) if m == "POST" and d and "labels" in d]
    assert sorted(added) == [
        "approval/not-needed",
        "approval/outdated",
        "queue/not-queued",
        "queue/not-queued",
        "queue/not-queued",  # every open PR gets a queue label, foreign ones too
    ]


def test_one_failing_pr_does_not_stop_the_sweep():
    api = Api(set(), {5: pr(number=5), 6: pr(number=6)}, {6: [review()]})
    del api.reviews[6]
    original = api.request

    def flaky(method, path, payload=None):
        if "/pulls/5/reviews" in path:
            raise gh.GitHubError("HTTP 500")
        return original(method, path, payload)

    api.request = flaky
    assert run(api) == 0
    assert any("labels" in str(d) for _, _, d in written(api))


def test_queue_and_failing_labels_follow_the_state():
    api = Api(
        {"queue/not-queued", "failing/old check", "dependencies"},
        {5: pr(author=20031065, ref="f")},
        queued={5},
        failed={5: ["k3d ArgoCD sync", "tofu fmt + validate"]},
    )
    assert run(api, PR="5") == 0
    added = {d["labels"][0] for m, _, d in written(api) if m == "POST" and d and "labels" in d}
    removed = {name for m, name, _ in written(api) if m == "DELETE"}
    assert added == {
        "approval/not-needed",
        "queue/in-queue",
        "failing/k3d ArgoCD sync",
        "failing/tofu fmt + validate",
    }
    assert removed == {"queue%2Fnot-queued", "failing%2Fold%20check"}  # cancelled/success: no label


def test_failing_label_names_are_safe_and_short():
    assert al.failing_label("a/b") == "failing/a-b"
    assert al.failing_label("x" * 80) == "failing/" + "x" * 42
    assert len(al.failing_label("y" * 80)) <= 50
    assert al.failing_label("evil\n,<script>") == "failing/evil-script"


def test_the_client_reads_the_queue_flag_and_refuses_graphql_errors():
    class Transport:
        def __init__(self, answer):
            self.answer = answer

        def request(self, method, path, payload=None):  # noqa: ARG002
            return self.answer

    yes = {"data": {"repository": {"pullRequest": {"isInMergeQueue": True}}}}
    assert gh.GitHubClient(Transport(yes), REPO).in_merge_queue(5)
    with pytest.raises(gh.GitHubError):
        gh.GitHubClient(Transport({"errors": [{"message": "x"}]}), REPO).in_merge_queue(5)
