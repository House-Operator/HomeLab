# pyright: basic
"""The three workflow-step helpers: gate, report and signature check, with a fake transport."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import github as gh
import pr_gate
import pr_report
import signed_commit
from report import Sanitizer

REPO = "House-Operator/HomeLab"
SHA = "a" * 40


class FakeTransport:
    def __init__(self, responses=None, error=None):
        self.responses, self.error, self.calls = responses or {}, error, []

    def request(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if self.error:
            raise self.error
        if (method, path) not in self.responses:
            raise gh.GitHubError(f"{method} {path} -> HTTP 404")
        return self.responses[(method, path)]


def pull(*, state="open", author=20031065, repo=REPO, base="main", ref="feat/x", sha=SHA):
    return {
        "state": state,
        "user": {"id": author},
        "head": {"sha": sha, "ref": ref, "repo": {"full_name": repo} if repo else None},
        "base": {"ref": base},
    }


def client(transport):
    return gh.GitHubClient(transport, REPO)


def api(number=7, **kwargs):
    return FakeTransport({("GET", f"/repos/{REPO}/pulls/{number}"): pull(**kwargs)})


# ── GitHubClient / validation ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text", ["", "0", "-1", "1 ", "12345678", "٣", "1e3", "1;rm", "\uff10\uff11"]
)
def test_bad_pull_request_numbers_are_refused(text):
    with pytest.raises(gh.GitHubError):
        gh.pull_request_number(text)


def test_a_good_number_is_accepted():
    assert gh.pull_request_number("1234567") == 1234567


@pytest.mark.parametrize("name", ["", "x", "a/", "/b", "a/b/../c", "a b/c", "a/b;c", "a\n/b"])
def test_bad_repository_names_are_refused(name):
    with pytest.raises(gh.GitHubError):
        gh.repository_name(name)


def test_the_client_parses_a_pull_request_and_survives_a_deleted_fork():
    assert client(api(repo=None)).pull_request(7).head_repo == ""
    parsed = client(api()).pull_request(7)
    assert (parsed.author_id, parsed.head_sha, parsed.base_ref) == (20031065, SHA, "main")


def test_an_unexpected_response_shape_is_an_error_not_a_crash():
    broken = FakeTransport({("GET", f"/repos/{REPO}/pulls/7"): ["not", "a", "mapping"]})
    with pytest.raises(gh.GitHubError):
        client(broken).pull_request(7)


def test_commit_ids_are_validated_before_they_reach_a_url():
    with pytest.raises(gh.GitHubError):
        client(FakeTransport()).commit_verified("../../x")


def test_transport_refuses_plain_http_and_empty_tokens_and_hides_the_token():
    with pytest.raises(gh.GitHubError):
        gh.UrllibTransport("", gh.API)
    with pytest.raises(gh.GitHubError):
        gh.UrllibTransport("tok", "http://api.github.com")
    assert "super-secret" not in repr(gh.UrllibTransport("super-secret"))


def test_http_errors_do_not_echo_bodies_or_tokens(monkeypatch):
    transport = gh.UrllibTransport("super-secret")

    class Boom:
        def open(self, request, timeout):  # noqa: ARG002
            raise gh.urllib.error.HTTPError(request.full_url, 403, "no", None, None)  # type: ignore[arg-type]

    transport._opener = Boom()  # type: ignore[assignment]
    with pytest.raises(gh.GitHubError) as caught:
        transport.request("GET", "/x")
    assert str(caught.value) == "GET /x -> HTTP 403"


def test_redirects_are_never_followed():
    handler = gh._NoRedirect()
    assert handler.redirect_request(None, None, 302, "", None, "https://evil/") is None  # type: ignore[arg-type]


# ── the gate ─────────────────────────────────────────────────────────────────────────────


def decide(**kwargs):
    return pr_gate.UpdateGate(REPO).decide(client(api(**kwargs)).pull_request(7))


def test_an_owner_pr_is_updated():
    assert decide() == pr_gate.Decision(True, head=SHA, ref="feat/x")


@pytest.mark.parametrize(
    "kwargs",
    [{"state": "closed"}, {"repo": "evil/fork"}, {"repo": None}, {"base": "dev"}],
)
def test_other_prs_are_not_touched(kwargs):
    decision = decide(**kwargs)
    assert not decision.go and "nothing to do" in decision.note


def test_a_foreign_author_is_pointed_to_the_renovate_box():
    decision = decide(author=1)
    assert not decision.go and "comment `/rebase`" in decision.note


def test_a_dependabot_pr_is_updated_but_only_on_its_own_branch_prefix():
    assert decide(author=49699333, ref="dependabot/github_actions/x").go
    assert not decide(author=49699333, ref="feat/x").go  # an id match alone is not enough


@pytest.mark.parametrize("kwargs", [{"ref": "-evil"}, {"ref": "a b"}, {"sha": "abc"}])
def test_an_unacceptable_branch_or_head_is_refused(kwargs):
    assert not decide(**kwargs).go


def run_gate(tmp_path, monkeypatch, number="7", **kwargs):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    env = {"GH_REPO": REPO, "PR": number, "GH_TOKEN": "ghs_x_token"}
    code = pr_gate.main(env, client(api(**kwargs)))
    return code, out.read_text() if out.exists() else ""


def test_main_writes_go_head_and_ref(tmp_path, monkeypatch):
    code, text = run_gate(tmp_path, monkeypatch)
    assert code == 0 and text == f"go=true\nhead={SHA}\nref=feat/x\n"


def test_main_writes_a_note_when_it_declines(tmp_path, monkeypatch):
    code, text = run_gate(tmp_path, monkeypatch, state="closed")
    assert code == 0 and text.startswith("go=false\nnote<<EOF_") and "nothing to do" in text


def test_main_fails_closed_on_a_bad_number_or_api_error(tmp_path, monkeypatch, capsys):
    assert run_gate(tmp_path, monkeypatch, number="7; rm")[0] == 1
    assert "::error::the pull request must be a number" in capsys.readouterr().out
    failing = client(FakeTransport(error=gh.GitHubError("GET /x -> HTTP 500")))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "o"))
    assert pr_gate.main({"GH_REPO": REPO, "PR": "7", "GH_TOKEN": "t"}, failing) == 1


# ── the report ───────────────────────────────────────────────────────────────────────────

ENV = {
    "GH_REPO": REPO,
    "PR": "7",
    "GH_TOKEN": "ghs_x_token",
    "GITHUB_RUN_ID": "99",
    "GITHUB_SERVER_URL": "https://github.com",
}


def posted(extra):
    transport = FakeTransport({("POST", f"/repos/{REPO}/issues/7/comments"): {}})
    code = pr_report.main({**ENV, **extra}, client(transport))
    return code, [c for c in transport.calls if c[1].endswith("/comments")]


def test_the_comment_has_status_text_and_a_run_link():
    code, calls = posted({"STATUS": "updated", "MESSAGE": "Merged `main` into `x`."})
    body = calls[0][2]["body"]
    assert code == 0
    assert body == (
        "**/rebase** (updated): Merged `main` into `x`.\n\n"
        f"[workflow run](https://github.com/{REPO}/actions/runs/99)\n"
    )


def test_the_gate_note_wins_over_the_message_and_defaults_apply():
    _, calls = posted({"NOTE": "Not eligible", "MESSAGE": "ignored"})
    assert "(skipped): Not eligible" in calls[0][2]["body"]
    _, calls = posted({})
    assert pr_report.FALLBACK in calls[0][2]["body"]


def test_untrusted_step_outputs_are_neutralised():
    hostile = "ok\x1b[31m\n::add-mask::x\n" + "y" * 10_000
    _, calls = posted({"STATUS": "<script>", "MESSAGE": hostile})
    body = calls[0][2]["body"]
    assert "(skipped)" in body and "\x1b" not in body and len(body) < 4300


def test_the_token_is_masked_in_the_comment():
    sanitizer = Sanitizer(["ghs_leaky_token"])
    env = gh.Environment({**ENV, "MESSAGE": "push said ghs_leaky_token"})
    assert "ghs_leaky_token" not in pr_report.ReportBuilder(sanitizer).build(env).render()


@pytest.mark.parametrize(
    "extra", [{"GITHUB_SERVER_URL": "http://evil"}, {"GITHUB_RUN_ID": "9/../x"}, {"PR": "x"}]
)
def test_a_bad_environment_fails_without_posting(extra, capsys):
    code, calls = posted(extra)
    assert code == 1 and calls == [] and "::error::" in capsys.readouterr().out


# ── the signature gate ───────────────────────────────────────────────────────────────────


def commit_api(verified):
    body = {"commit": {"verification": {"verified": verified}}}
    return client(FakeTransport({("GET", f"/repos/{REPO}/commits/{SHA}"): body}))


def test_a_verified_commit_passes(capsys):
    assert signed_commit.main({"GH_REPO": REPO, "SHA": SHA, "GH_TOKEN": "t"}, commit_api(True)) == 0
    assert "verified" in capsys.readouterr().out


@pytest.mark.parametrize("verified", [False, None, "true"])
def test_anything_but_true_is_refused(verified, capsys):
    env = {"GH_REPO": REPO, "SHA": SHA, "GH_TOKEN": "t"}
    assert signed_commit.main(env, commit_api(verified)) == 1
    assert "refusing to fetch Vault secrets" in capsys.readouterr().out


def test_a_missing_sha_or_token_is_refused(capsys):
    assert signed_commit.main({"GH_REPO": REPO, "GH_TOKEN": "t"}, commit_api(True)) == 1
    assert signed_commit.main({"GH_REPO": REPO, "SHA": SHA}) == 1


# ── the automatic run (update-open-prs.yaml): quiet unless the owner must act, once per text ─────────


def auto(extra, comments=()):
    transport = FakeTransport(
        {
            ("GET", f"/repos/{REPO}/issues/7/comments?per_page=100"): [
                {"body": b} for b in comments
            ],
            ("POST", f"/repos/{REPO}/issues/7/comments"): {},
        }
    )
    code = pr_report.main({**ENV, "AUTO": "true", **extra}, client(transport))
    return code, [c for c in transport.calls if c[0] == "POST" and c[1].endswith("/comments")]


@pytest.mark.parametrize("status", ["updated", "up-to-date", "skipped"])
def test_an_automatic_run_does_not_comment_on_success(status):
    assert auto({"STATUS": status, "MESSAGE": "m"}) == (0, [])


def test_an_automatic_conflict_is_reported_once_per_distinct_text():
    code, posts = auto({"STATUS": "conflicts", "MESSAGE": "`x` conflicts with `main`."})
    assert code == 0 and len(posts) == 1
    body = posts[0][2]["body"]
    assert body.startswith("<!-- rebase:") and "(conflicts)" in body
    marker = body.splitlines()[0]
    assert auto(
        {"STATUS": "conflicts", "MESSAGE": "`x` conflicts with `main`."},
        comments=[f"{marker}\nold"],
    ) == (0, [])
    assert (
        len(
            auto(
                {"STATUS": "conflicts", "MESSAGE": "another file now"}, comments=[f"{marker}\nold"]
            )[1]
        )
        == 1
    )


def test_a_manual_rebase_still_always_comments():
    assert len(posted({"STATUS": "updated", "MESSAGE": "m"})[1]) == 1


# ── labels ───────────────────────────────────────────────────────────────────────────────


def labelled(extra, existing=None):
    base = f"/repos/{REPO}"
    transport = FakeTransport(
        {
            ("POST", f"{base}/labels"): {},
            ("POST", f"{base}/issues/7/labels"): [],
            ("DELETE", f"{base}/issues/7/labels/merge-conflict"): [],
            ("POST", f"{base}/issues/7/comments"): {},
            ("GET", f"{base}/issues/7/comments?per_page=100"): [],
        }
    )
    code = pr_report.main({**ENV, **extra}, client(transport))
    return code, [(m, p, b) for m, p, b in transport.calls if "labels" in p]


def test_an_updated_branch_gets_branch_updated_and_loses_merge_conflict():
    code, calls = labelled({"STATUS": "updated", "MESSAGE": "m"})
    base = f"/repos/{REPO}"
    assert code == 0
    assert ("POST", f"{base}/issues/7/labels", {"labels": ["branch-updated"]}) in calls
    assert ("DELETE", f"{base}/issues/7/labels/merge-conflict", None) in calls


def test_a_conflict_gets_merge_conflict_and_up_to_date_clears_it():
    base = f"/repos/{REPO}"
    _, calls = labelled({"STATUS": "conflicts", "MESSAGE": "m"})
    assert ("POST", f"{base}/issues/7/labels", {"labels": ["merge-conflict"]}) in calls
    _, calls = labelled({"STATUS": "up-to-date", "MESSAGE": "m", "AUTO": "true"})
    assert [c[0] for c in calls] == ["DELETE"]


def test_skipped_and_failed_runs_touch_no_labels():
    assert labelled({"STATUS": "skipped"})[1] == []
    assert labelled({"STATUS": "failed", "MESSAGE": "m"})[1] == []


def test_a_label_error_never_fails_the_report(capsys):
    transport = FakeTransport({("POST", f"/repos/{REPO}/issues/7/comments"): {}})
    code = pr_report.main({**ENV, "STATUS": "conflicts", "MESSAGE": "m"}, client(transport))
    assert code == 0 and "labels not updated" in capsys.readouterr().out
    assert any(c[1].endswith("/comments") for c in transport.calls)


def test_update_branch_puts_the_expected_head_and_refuses_a_bad_sha():
    path = f"/repos/{REPO}/pulls/7/update-branch"
    transport = FakeTransport({("PUT", path): {}})
    client(transport).update_branch(7, SHA)
    assert transport.calls == [("PUT", path, {"expected_head_sha": SHA})]
    with pytest.raises(gh.GitHubError):
        client(transport).update_branch(7, "main; rm -rf")
