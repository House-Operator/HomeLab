# pyright: basic
"""approval_carry: an approval survives a rebase (same change), nothing else."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import approval_carry as ac
import github as gh

REPO = "House-Operator/HomeLab"
APPROVED, HEAD = "a" * 40, "b" * 40


def patch(*lines, at=10):
    return f"@@ -{at},3 +{at},3 @@ context\n unchanged\n" + "\n".join(lines) + "\n more"


def file(name="values.yaml", body=None, status="modified"):
    return {"filename": name, "status": status, "patch": body or patch("-tag: 1", "+tag: 2")}


def review(state="APPROVED", sha=APPROVED, user=20031065):
    return gh.Review(user, "ogizhelev", state, sha)


class Api:
    """compare answers per head sha; files = None means 'the API call fails'."""

    def __init__(self, files_by_sha):
        self.files_by_sha = files_by_sha

    def request(self, method, path, payload=None):  # noqa: ARG002
        sha = path.split("...")[1].split("?")[0]
        files = self.files_by_sha.get(sha)
        if files is None:
            raise gh.GitHubError("HTTP 404")
        return {"files": files}


def client(files_by_sha):
    return gh.GitHubClient(Api(files_by_sha), REPO)


def pull(sha=HEAD):
    return gh.PullRequest(5, "open", 364831651, sha, "renovate/x", REPO, "main")


def test_the_same_change_at_other_line_numbers_is_the_same_change():
    api = client(
        {
            APPROVED: [file(body=patch("-tag: 1", "+tag: 2", at=10))],
            HEAD: [file(body=patch("-tag: 1", "+tag: 2", at=42))],
        }
    )
    assert ac.same_change(api, APPROVED, HEAD)


def test_another_version_is_another_change():
    api = client(
        {
            APPROVED: [file(body=patch("-tag: 1", "+tag: 2"))],
            HEAD: [file(body=patch("-tag: 1", "+tag: 3"))],
        }
    )
    assert not ac.same_change(api, APPROVED, HEAD)


def test_an_extra_or_missing_file_is_another_change():
    one = [file()]
    two = [file(), file("other.yaml")]
    assert not ac.same_change(client({APPROVED: one, HEAD: two}), APPROVED, HEAD)
    assert not ac.same_change(client({APPROVED: two, HEAD: one}), APPROVED, HEAD)


def test_the_order_of_files_does_not_matter():
    a, b = file("a.yaml"), file("b.yaml")
    assert ac.same_change(client({APPROVED: [a, b], HEAD: [b, a]}), APPROVED, HEAD)


def test_what_cannot_be_compared_is_not_the_same():
    no_patch = {"filename": "img.png", "status": "added"}
    assert not ac.same_change(client({APPROVED: [no_patch], HEAD: [no_patch]}), APPROVED, HEAD)
    big = [file(f"f{n}.yaml") for n in range(gh.COMPARE_PAGE)]  # a full page: maybe more
    assert not ac.same_change(client({APPROVED: big, HEAD: big}), APPROVED, HEAD)


def test_a_vanished_approved_commit_means_not_covered():
    assert not ac.same_change(client({HEAD: [file()]}), APPROVED, HEAD)  # 404 for APPROVED


def test_coverage_cases():
    same = client({APPROVED: [file()], HEAD: [file()]})
    other = client({APPROVED: [file()], HEAD: [file(body=patch("-tag: 1", "+tag: 9"))]})
    assert ac.coverage(same, pull(), [review()]) == ("carried", APPROVED)
    assert ac.coverage(same, pull(APPROVED), [review()]) == ("current", APPROVED)
    assert ac.coverage(other, pull(), [review()]) == ("outdated", APPROVED)
    assert ac.coverage(same, pull(), []) == ("none", "")
    assert ac.coverage(same, pull(), [review(), review("DISMISSED")]) == ("none", "")
    assert ac.coverage(same, pull(), [review(user=7)]) == ("none", "")  # a stranger's approval


def run(tmp_path, monkeypatch, api, reviews):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    original = gh.GitHubClient.reviews
    gh.GitHubClient.reviews = lambda self, number: reviews  # type: ignore[method-assign]
    try:
        code = ac.main({"GH_REPO": REPO, "PR": "5", "GH_TOKEN": "t"}, api)
    finally:
        gh.GitHubClient.reviews = original  # type: ignore[method-assign]
    return code, out.read_text() if out.exists() else ""


def test_main_reports_covered_for_a_rebase(tmp_path, monkeypatch):
    class Both(Api):
        def request(self, method, path, payload=None):
            if "/pulls/5" in path and "reviews" not in path:
                return {
                    "state": "open",
                    "user": {"id": 364831651},
                    "head": {"sha": HEAD, "ref": "renovate/x", "repo": {"full_name": REPO}},
                    "base": {"ref": "main"},
                }
            return super().request(method, path, payload)

    api = gh.GitHubClient(Both({APPROVED: [file()], HEAD: [file()]}), REPO)
    code, out = run(tmp_path, monkeypatch, api, [review()])
    assert code == 0
    assert "covered=true" in out and "how=carried" in out and f"approved={APPROVED}" in out
