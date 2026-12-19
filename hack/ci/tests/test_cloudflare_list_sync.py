# pyright: basic
"""The Cloudflare list sync against a fake Cloudflare, UptimeRobot and GitHub (no network)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloudflare_list_sync as cls

TOKEN = "cf-secret-token-value"  # noqa: S105
ACCOUNT = "acc1"
LIST_ID = "list1"
LISTS = f"{cls.API}/accounts/{ACCOUNT}/rules/lists"
ITEMS = f"{LISTS}/{LIST_ID}/items"

UPTIME_URL = "https://uptimerobot.com/inc/files/ips/IPv4andIPv6.txt"
META_URL = "https://api.github.com/meta"
UPTIME = [f"203.0.{i // 250}.{i % 250 + 1}" for i in range(60)] + ["2001:db8::1"]
HOOKS = ["192.30.252.0/22", "185.199.108.0/22", "140.82.112.0/20", "2a0a:a440::/29"]


SOURCES_YAML = """
list: trusted_sources
sources:
  - {name: uptimerobot, url: https://uptimerobot.com/inc/files/ips/IPv4andIPv6.txt, format: lines, min_entries: 50}
  - {name: github-hooks, url: https://api.github.com/meta, format: json, path: hooks, min_entries: 3}
"""


def ok(result, **extra) -> tuple[int, str]:
    return 200, json.dumps({"success": True, "result": result, **extra})


class Fake:
    """Routes the exact URLs the script calls; records every request."""

    def __init__(
        self,
        *,
        current=None,
        kind="ip",
        uptime=None,
        hooks=None,
        accounts=None,
        op_status=("completed",),
    ):
        self.current = list(current or [])
        self.kind = kind
        self.uptime = UPTIME if uptime is None else uptime
        self.hooks = HOOKS if hooks is None else hooks
        self.accounts = [{"id": ACCOUNT}] if accounts is None else accounts
        self.op_status = list(op_status)
        self.calls: list[tuple[str, str, dict, bytes | None]] = []

    def request(self, method, url, headers, body=None):  # noqa: PLR0911
        self.calls.append((method, url, dict(headers), body))
        if url == UPTIME_URL:
            return 200, "\n".join(self.uptime) + "\n"
        if url == META_URL:
            return 200, json.dumps({"hooks": self.hooks})
        if url.startswith(f"{cls.API}/accounts?"):
            return ok(self.accounts)
        if url == LISTS:
            return ok([{"id": LIST_ID, "name": "trusted_sources", "kind": self.kind}])
        if url.startswith(ITEMS) and method == "GET":
            if "cursor=p2" in url:
                return ok(self.current[1:], result_info={"cursors": {}})
            if len(self.current) > 1 and "cursor=" not in url:
                return ok(self.current[:1], result_info={"cursors": {"after": "p2"}})
            return ok(self.current, result_info={"cursors": {}})
        if url == ITEMS and method == "PUT":
            return ok({"operation_id": "op1"})
        if url == f"{LISTS}/bulk_operations/op1":
            status = self.op_status.pop(0) if len(self.op_status) > 1 else self.op_status[0]
            return ok({"status": status, "error": "boom"})
        return 404, "{}"

    def puts(self):
        return [c for c in self.calls if c[0] == "PUT"]


def run(fake, capsys, **env):
    values = {"CLOUDFLARE_API_TOKEN": TOKEN, "CLOUDFLARE_ACCOUNT_ID": ACCOUNT, **env}
    code = cls.main(values, fake, sleep=lambda _: None)
    return code, capsys.readouterr().out


def existing(addresses, comment="old"):
    return [{"ip": a, "comment": comment} for a in addresses]


def test_replaces_the_list_with_both_sources(capsys):
    fake = Fake(current=existing(["198.51.100.1"]), op_status=("pending", "running", "completed"))
    code, out = run(fake, capsys)
    assert code == 0
    (put,) = fake.puts()
    sent = json.loads(put[3] or b"")
    assert {i["ip"] for i in sent} == set(UPTIME) | {
        "192.30.252.0/22",
        "185.199.108.0/22",
        "140.82.112.0/20",
        "2a0a:a440::/29",
    }
    assert {i["comment"] for i in sent} == {"uptimerobot", "github-hooks"}
    assert sent == sorted(sent, key=lambda i: i["ip"])
    assert put[2]["Authorization"] == f"Bearer {TOKEN}"
    assert "added 65" in out and "removed 1" in out and "1 -> 65" in out


def test_unchanged_list_is_not_written(capsys):
    current = [{"ip": ip, "comment": "uptimerobot"} for ip in UPTIME] + [
        {"ip": h, "comment": "github-hooks"} for h in HOOKS
    ]
    fake = Fake(current=current)
    code, out = run(fake, capsys)
    assert code == 0 and not fake.puts()
    assert "up to date" in out


def test_only_a_comment_change_is_written(capsys):
    current = [{"ip": ip, "comment": "x"} for ip in UPTIME] + [
        {"ip": h, "comment": "github-hooks"} for h in HOOKS
    ]
    fake = Fake(current=current)
    assert run(fake, capsys)[0] == 0
    assert len(fake.puts()) == 1


def test_pagination_reads_every_page(capsys):
    current = [{"ip": ip, "comment": "uptimerobot"} for ip in UPTIME] + [
        {"ip": h, "comment": "github-hooks"} for h in HOOKS
    ]
    fake = Fake(current=current)
    run(fake, capsys)
    assert any("cursor=p2" in c[1] for c in fake.calls)
    assert not fake.puts()  # both pages were seen, so nothing looked missing


def test_small_uptimerobot_download_leaves_the_list_alone(capsys):
    fake = Fake(current=existing(["198.51.100.1"]), uptime=["203.0.113.1"])
    code, out = run(fake, capsys)
    assert code == 1 and not fake.puts()
    assert "uptimerobot: only 1 entries" in out


def test_github_without_hooks_leaves_the_list_alone(capsys):
    fake = Fake(hooks=[])
    code, out = run(fake, capsys)
    assert code == 1 and not fake.puts()
    assert "github-hooks: only 0 entries" in out


def test_bad_address_is_rejected(capsys):
    fake = Fake(uptime=[*UPTIME, "not-an-ip"])
    code, out = run(fake, capsys)
    assert code == 1 and not fake.puts()
    assert "not an IP" in out


@pytest.mark.parametrize("bad", ["10.0.0.0/7", "2001:db8::/65", "2000::/11"])
def test_ranges_cloudflare_would_refuse_are_rejected(bad):
    with pytest.raises(cls.SyncError):
        cls.canonical(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.2.3.4", "1.2.3.4"),
        ("1.2.3.4/32", "1.2.3.4"),
        ("192.30.252.0/22", "192.30.252.0/22"),
        ("2001:DB8::1", "2001:db8::1"),
    ],
)
def test_canonical_spelling(raw, expected):
    assert cls.canonical(raw) == expected


def test_large_shrink_is_refused(capsys):
    many = [f"198.51.{i // 250}.{i % 250 + 1}" for i in range(500)]
    fake = Fake(current=existing(many))
    code, out = run(fake, capsys)
    assert code == 1 and not fake.puts()
    assert "refusing to shrink" in out


def test_too_many_entries_are_refused(capsys, monkeypatch):
    monkeypatch.setattr(cls, "MAX_ITEMS", 10)
    code, out = run(Fake(), capsys)
    assert code == 1 and "exceed" in out


def test_failed_operation_fails_the_run(capsys):
    fake = Fake(current=existing(["198.51.100.1"]), op_status=("failed",))
    code, out = run(fake, capsys)
    assert code == 1 and "could not apply" in out


def test_operation_that_never_finishes_times_out(capsys):
    fake = Fake(current=existing(["198.51.100.1"]), op_status=("pending",))
    code, out = run(fake, capsys)
    assert code == 1 and "in time" in out


def test_list_of_the_wrong_kind(capsys):
    code, out = run(Fake(kind="hostname"), capsys)
    assert code == 1 and "not an IP list" in out


def test_missing_list_name(capsys, tmp_path):
    sources = tmp_path / "sources.yaml"
    sources.write_text(SOURCES_YAML.replace("trusted_sources", "other"))
    code, out = run(Fake(), capsys, CLOUDFLARE_SOURCES_FILE=str(sources))
    assert code == 1 and "no list named other" in out


def test_account_is_discovered_when_only_one(capsys):
    fake = Fake(current=existing(["198.51.100.1"]))
    code, _ = run(fake, capsys, CLOUDFLARE_ACCOUNT_ID="")
    assert code == 0 and len(fake.puts()) == 1


def test_several_accounts_need_an_explicit_choice(capsys):
    fake = Fake(accounts=[{"id": "a"}, {"id": "b"}])
    code, out = run(fake, capsys, CLOUDFLARE_ACCOUNT_ID="")
    assert code == 1 and "CLOUDFLARE_ACCOUNT_ID" in out and not fake.puts()


def test_missing_token(capsys):
    code = cls.main({}, Fake(), sleep=lambda _: None)
    assert code == 1
    assert "CLOUDFLARE_API_TOKEN" in capsys.readouterr().out


def test_token_is_never_printed(capsys):
    class Leaky(Fake):
        def request(self, method, url, headers, body=None):
            if method == "PUT":
                return 500, json.dumps({"success": False, "errors": [{"message": f"bad {TOKEN}"}]})
            return super().request(method, url, headers, body)

    code, out = run(Leaky(current=existing(["198.51.100.1"])), capsys)
    assert code == 1
    assert TOKEN not in out and "***" in out
    assert TOKEN not in repr(cls.Cloudflare(Fake(), TOKEN))


def test_real_transport_refuses_plain_http():
    with pytest.raises(cls.SyncError):
        cls.UrllibHttp().request("GET", "http://example.com/", {})


def test_committed_sources_file_is_valid():
    config = cls.load_config(cls.DEFAULT_SOURCES)
    assert config.list_name == "trusted_sources"
    assert {source.name for source in config.sources} >= {"uptimerobot", "github-hooks"}


def test_a_new_source_in_the_file_is_fetched_without_code_changes(capsys, tmp_path):
    class Extra(Fake):
        def request(self, method, url, headers, body=None):
            if url == "https://example.org/ips.txt":
                return 200, "# a comment\n198.51.100.7\n198.51.100.0/24  # trailing\n"
            return super().request(method, url, headers, body)

    sources = tmp_path / "sources.yaml"
    sources.write_text(
        SOURCES_YAML + "  - {name: extra, url: https://example.org/ips.txt, format: lines}\n"
    )
    fake = Extra(current=existing(["198.51.100.1"]))
    assert run(fake, capsys, CLOUDFLARE_SOURCES_FILE=str(sources))[0] == 0
    sent = {i["ip"]: i["comment"] for i in json.loads(fake.puts()[0][3] or b"")}
    assert sent["198.51.100.7"] == "extra" and sent["198.51.100.0/24"] == "extra"


def test_failing_extra_source_leaves_the_list_alone(capsys, tmp_path):
    sources = tmp_path / "sources.yaml"
    sources.write_text(
        SOURCES_YAML + "  - {name: gone, url: https://example.org/none, format: lines}\n"
    )
    fake = Fake(current=existing(["198.51.100.1"]))
    code, out = run(fake, capsys, CLOUDFLARE_SOURCES_FILE=str(sources))
    assert code == 1 and not fake.puts() and "gone: HTTP 404" in out


@pytest.mark.parametrize(
    ("snippet", "message"),
    [
        ("[]", "mapping"),
        ("{list: x}", "non-empty list"),
        ("{list: x, sources: [{name: a, url: http://x/, format: lines}]}", "https"),
        ("{list: x, sources: [{name: a, url: https://x/, format: xml}]}", "format"),
        ("{list: x, sources: [{name: a, url: https://x/, format: json}]}", "path"),
        ("{list: x, sources: [{name: a, url: https://x/, format: lines, path: p}]}", "path"),
        (
            "{list: x, sources: [{name: a, url: https://x/, format: lines, min_entries: 0}]}",
            "min_entries",
        ),
        (
            "{list: x, sources: [{name: a, url: https://x/, format: lines, typo: 1}]}",
            "unknown keys",
        ),
        (
            "{list: x, sources: [{name: a, url: https://x/, format: lines},"
            " {name: a, url: https://y/, format: lines}]}",
            "unique",
        ),
    ],
)
def test_sources_file_mistakes_are_named(snippet, message):
    from ruamel.yaml import YAML

    with pytest.raises(cls.SyncError, match=message):
        cls.parse_config(YAML(typ="safe").load(snippet))


def test_unreadable_sources_file(capsys, tmp_path):
    code, out = run(Fake(), capsys, CLOUDFLARE_SOURCES_FILE=str(tmp_path / "missing.yaml"))
    assert code == 1 and "cannot read" in out
