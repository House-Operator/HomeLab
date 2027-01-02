"""cf-gateway-dns-sync (k8s/infra/network/cf-gateway-dns-sync/files/sync.py) against an in-process fake of the
Pi-hole v6 API and the Cloudflare Gateway rules API.

Pins what matters: a first run creates one rule per IP set, a second run writes NOTHING, a name removed from the
Pi-hole leaves its rule and a rule nobody maps to any more is deleted, duplicates (in the Pi-hole and in
Cloudflare) are reduced to one, transient errors are retried with exponential backoff while 4xx are not, and no
secret ever reaches the log.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

SCRIPT = Path(__file__).resolve().parents[3] / "k8s/infra/network/cf-gateway-dns-sync/files/sync.py"
spec = importlib.util.spec_from_file_location("cf_gateway_dns_sync", SCRIPT)
assert spec
assert spec.loader
sync = importlib.util.module_from_spec(spec)
sys.modules["cf_gateway_dns_sync"] = sync
spec.loader.exec_module(sync)

TOKEN = "cf-token-SECRET"
ACCOUNT = "a" * 32
PASSWORD = "pihole-password-SECRET"
HOSTS = [
    "10.10.6.6 pi.lan",
    "10.10.4.60 hass.lan grafana.lan",
    "10.10.4.60 grafana.lan",  # listed twice
    "10.10.4.61 mqtt.lan",
    "10.10.4.62 frigate.lan",
    "fe80::1 v6.lan",  # IPv6: skipped
    "10.10.4.70 other.example",  # not .lan
]
CNAMES = ["argocd.lan,hass.lan", "ghost.lan,missing.lan"]


class FakeWorld:
    """Pi-hole records + Cloudflare rules, and scripted failures."""

    def __init__(self) -> None:
        self.hosts = list(HOSTS)
        self.cnames = list(CNAMES)
        self.rules: dict[str, dict[str, Any]] = {}
        self.next_id = 1
        self.writes: list[str] = []
        self.failures: dict[str, list[tuple[int, dict[str, str]]]] = {}  # "METHOD path-prefix" -> answers
        self.requests: list[str] = []
        self.no_password = False
        self.echo_pad = -1  # >= 0: error answers echo the credentials they were sent, after this padding

    def add_rule(
        self, name: str, traffic: str, ips: list[str], precedence: int = 5000, action: str = "override",
        settings: dict[str, Any] | None = None,
    ) -> str:
        rule_id = f"id{self.next_id}"
        self.next_id += 1
        self.rules[rule_id] = {
            "id": rule_id, "name": name, "traffic": traffic, "enabled": True, "action": action,
            "rule_settings": settings if settings is not None else {"override_ips": ips}, "precedence": precedence,
        }
        return rule_id


def make_handler(world: FakeWorld) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _send(self, status: int, payload: object, headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _handle(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            world.requests.append(f"{method} {self.path}")
            for key, answers in world.failures.items():
                verb, prefix = key.split(" ", 1)
                if verb == method and self.path.startswith(prefix) and answers:
                    status, headers = answers.pop(0)
                    message = "scripted"
                    if world.echo_pad >= 0:
                        sent = [self.headers.get("Authorization", ""), self.headers.get("sid", ""), json.dumps(body)]
                        message = "x" * world.echo_pad + " ".join(sent)
                    self._send(status, {"success": False, "errors": [{"code": status, "message": message}]}, headers)
                    return
            if self.path.startswith("/api/auth"):
                if method == "POST":
                    ok = body == {"password": PASSWORD}
                    if world.no_password:
                        session = {"valid": True, "sid": None, "message": "no password set"}
                    else:
                        session = {"valid": True, "sid": "sid-1"} if ok else {"valid": False, "sid": None, "message": "password incorrect"}
                    self._send(200, {"session": session})
                else:
                    self._send(204, None)
            elif self.path.startswith("/api/config/dns/"):
                assert world.no_password or self.headers.get("sid") == "sid-1"
                key = self.path.rsplit("/", 1)[1]
                value = world.hosts if key == "hosts" else world.cnames
                self._send(200, {"config": {"dns": {key: value}}})
            elif "/gateway/rules" in self.path:
                assert self.headers.get("Authorization") == f"Bearer {TOKEN}"
                self._rules(method, body)
            else:
                self._send(404, {})

        def _rules(self, method: str, body: dict[str, Any] | None) -> None:
            rule_id = self.path.rstrip("/").rsplit("/", 1)[1]
            if method == "GET":
                self._send(200, {"success": True, "result": list(world.rules.values())})
            elif method == "POST" and body is not None:
                world.writes.append(f"POST {body['name']}")
                created = world.add_rule(
                    body["name"], body["traffic"], body["rule_settings"].get("override_ips", []), body["precedence"],
                    action=body["action"], settings=body["rule_settings"],
                )
                self._send(200, {"success": True, "result": world.rules[created]})
            elif method == "PUT" and body is not None:
                world.writes.append(f"PUT {body['name']}")
                world.rules[rule_id].update(
                    traffic=body["traffic"], enabled=True, action=body["action"],
                    rule_settings=body["rule_settings"], precedence=body["precedence"],
                )
                self._send(200, {"success": True, "result": world.rules[rule_id]})
            elif method == "DELETE":
                world.writes.append(f"DELETE {world.rules[rule_id]['name']}")
                del world.rules[rule_id]
                self._send(200, {"success": True})

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._handle("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._handle("DELETE")

    return Handler


@pytest.fixture
def world() -> Iterator[tuple[FakeWorld, str]]:
    state = FakeWorld()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    monkeypatch.setattr(sync.time, "sleep", recorded.append)
    return recorded


@pytest.fixture
def secrets_dir(tmp_path: Path, world: tuple[FakeWorld, str]) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir()
    (directory / "CF_API_TOKEN").write_text(TOKEN + "\n")
    (directory / "CF_ACCOUNT_ID").write_text(ACCOUNT)
    (directory / "PIHOLE_PASSWORD").write_text(PASSWORD)
    (directory / "PIHOLE_URL").write_text(world[1] + "/")
    return directory


def run(secrets: Path, base: str, **env: str) -> int:
    environment = {"SECRETS_DIR": str(secrets), "CF_API_BASE": f"{base}/client/v4", "DRY_RUN": "false", "MIN_RECORDS": "3"}
    return int(sync.main({**environment, **env}))


# --------------------------------------------------------------------------- pure functions


def test_host_records_are_deduplicated_and_merge_the_ips_of_a_repeated_name() -> None:
    records = sync.parse_host_records(["10.0.0.1 a.lan B.lan.", "10.0.0.2 a.lan", "::1 v6.lan", "bad", "x y"])
    assert {name: sorted(map(str, ips)) for name, ips in records.items()} == {
        "a.lan": ["10.0.0.1", "10.0.0.2"],
        "b.lan": ["10.0.0.1"],
    }


def test_cnames_resolve_to_the_ips_of_a_local_target_and_unknown_targets_are_skipped() -> None:
    records = sync.parse_host_records(["10.0.0.1 a.lan"])
    resolved = sync.resolve_cnames(["alias.lan,A.lan.", "alias.lan,a.lan,300", "ghost.lan,nowhere.lan"], records)
    assert list(resolved) == ["alias.lan"]
    assert {str(ip) for ip in resolved["alias.lan"]} == {"10.0.0.1"}


def test_names_with_the_same_ips_share_one_rule_in_ip_order() -> None:
    records = sync.parse_host_records(["10.0.0.10 b.lan", "10.0.0.2 a.lan c.lan", "10.0.0.2 d.lan", "10.0.0.2 z.lan", "10.0.0.10 z.lan"])
    rules = sync.build_desired_rules(records, "p ", 100)
    assert list(rules) == ["p 10.0.0.2", "p 10.0.0.2,10.0.0.10", "p 10.0.0.10"]
    assert rules["p 10.0.0.2"].hostnames == ("a.lan", "c.lan", "d.lan")
    assert [rules[name].precedence for name in rules] == [100, 101, 102]
    assert rules["p 10.0.0.2,10.0.0.10"].hostnames == ("z.lan",)
    assert rules["p 10.0.0.2,10.0.0.10"].ips == ("10.0.0.2", "10.0.0.10")


def test_retry_policy_doubles_caps_and_honours_the_server_hint() -> None:
    policy = sync.RetryPolicy(attempts=5, base_delay=1.0, max_delay=5.0)
    for attempt, ceiling in [(1, 1.0), (2, 2.0), (3, 4.0), (4, 5.0), (5, 5.0)]:
        assert ceiling / 2 <= policy.delay(attempt) <= ceiling
    assert policy.delay(1, hint=3.0) == 3.0
    assert policy.delay(1, hint=99.0) == 5.0
    with pytest.raises(sync.ConfigError):
        sync.RetryPolicy(attempts=0)


# --------------------------------------------------------------------------- the whole run


def test_first_run_creates_one_rule_per_ip_set_and_a_second_run_writes_nothing(
    world: tuple[FakeWorld, str], secrets_dir: Path
) -> None:
    state, base = world
    assert run(secrets_dir, base) == 0
    by_name = {rule["name"]: rule for rule in state.rules.values()}
    assert sorted(by_name) == ["homelab-lan 10.10.4.60", "homelab-lan 10.10.4.61", "homelab-lan 10.10.4.62", "homelab-lan 10.10.6.6", "homelab-lan AAAA"]
    assert by_name["homelab-lan 10.10.4.60"]["traffic"] == 'dns.fqdn in {"argocd.lan" "grafana.lan" "hass.lan"}'
    aaaa = by_name["homelab-lan AAAA"]
    assert (aaaa["action"], aaaa["rule_settings"]) == ("block", {"block_page_enabled": False})
    assert aaaa["traffic"] == (
        'dns.fqdn in {"argocd.lan" "frigate.lan" "grafana.lan" "hass.lan" "mqtt.lan" "pi.lan"}'
        ' and dns.query_rtype == "AAAA"'
    )
    others = [rule["precedence"] for name, rule in by_name.items() if name != "homelab-lan AAAA"]
    assert aaaa["precedence"] == 4999 < min(others)  # evaluated before every override
    state.writes.clear()
    assert run(secrets_dir, base) == 0
    assert state.writes == []


def test_a_name_removed_from_the_pihole_leaves_its_rule_and_an_emptied_rule_is_deleted(
    world: tuple[FakeWorld, str], secrets_dir: Path
) -> None:
    state, base = world
    assert run(secrets_dir, base) == 0
    state.writes.clear()
    state.hosts = [h for h in state.hosts if "grafana.lan" not in h or "hass.lan" in h]
    state.hosts[state.hosts.index("10.10.4.60 hass.lan grafana.lan")] = "10.10.4.60 hass.lan"
    state.hosts = [h for h in state.hosts if "mqtt.lan" not in h]  # the only name of 10.10.4.61
    assert run(secrets_dir, base) == 0
    assert sorted(state.writes) == [
        "DELETE homelab-lan 10.10.4.61", "PUT homelab-lan 10.10.4.60", "PUT homelab-lan AAAA",
    ]
    names = {rule["name"]: rule for rule in state.rules.values()}
    assert "homelab-lan 10.10.4.61" not in names
    assert names["homelab-lan 10.10.4.60"]["traffic"] == 'dns.fqdn in {"argocd.lan" "hass.lan"}'


def test_duplicate_and_foreign_rules_are_handled_and_only_owned_rules_are_touched(
    world: tuple[FakeWorld, str], secrets_dir: Path
) -> None:
    state, base = world
    wanted = 'dns.fqdn in {"argocd.lan" "grafana.lan" "hass.lan"}'
    state.add_rule("homelab-lan 10.10.4.60", wanted, ["10.10.4.60"])
    state.add_rule("homelab-lan 10.10.4.60", wanted, ["10.10.4.60"])  # duplicate
    foreign = state.add_rule("someone-elses rule", 'dns.fqdn in {"x.lan"}', ["1.1.1.1"])
    stale = state.add_rule("homelab-lan 10.99.0.1", 'dns.fqdn in {"gone.lan"}', ["10.99.0.1"])
    assert run(secrets_dir, base) == 0
    assert foreign in state.rules
    assert stale not in state.rules
    owned = [r["name"] for r in state.rules.values() if r["name"].startswith("homelab-lan ")]
    assert sorted(owned) == sorted(set(owned)) == ["homelab-lan 10.10.4.60", "homelab-lan 10.10.4.61", "homelab-lan 10.10.4.62", "homelab-lan 10.10.6.6", "homelab-lan AAAA"]


def test_dry_run_is_the_default_and_writes_nothing(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    state, base = world
    caplog.set_level(logging.INFO)
    environment = {"SECRETS_DIR": str(secrets_dir), "CF_API_BASE": f"{base}/client/v4", "MIN_RECORDS": "3"}
    assert sync.main(environment) == 0
    assert state.writes == []
    assert any("CREATE homelab-lan 10.10.4.60" in r.message for r in caplog.records)
    assert any("DRY RUN" in r.message for r in caplog.records)


def test_too_few_records_refuse_to_touch_cloudflare(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    state, base = world
    state.add_rule("homelab-lan 10.10.4.60", 'dns.fqdn in {"a.lan"}', ["10.10.4.60"])
    state.hosts = ["10.10.6.6 pi.lan"]
    assert run(secrets_dir, base, MIN_RECORDS="5") == 1
    assert state.writes == []
    assert "refusing to change Cloudflare" in caplog.text


# --------------------------------------------------------------------------- errors and retries


def test_transient_errors_are_retried_with_growing_delays(world: tuple[FakeWorld, str], secrets_dir: Path, sleeps: list[float]) -> None:
    state, base = world
    state.failures["GET /client/v4"] = [(503, {}), (500, {}), (502, {})]
    assert run(secrets_dir, base, RETRY_ATTEMPTS="4", RETRY_BASE_DELAY="1", RETRY_MAX_DELAY="30") == 0
    assert len(sleeps) == 3
    assert 0.5 <= sleeps[0] <= 1.0 <= sleeps[2] <= 4.0
    assert sleeps[0] <= 1.0 < sleeps[1] * 2 + 0.01 <= 4.01


def test_retry_after_is_honoured_and_attempts_are_limited(world: tuple[FakeWorld, str], secrets_dir: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    state, base = world
    state.failures["GET /client/v4"] = [(429, {"Retry-After": "7"})] * 5
    assert run(secrets_dir, base, RETRY_ATTEMPTS="3") == 1
    assert sleeps == [7.0, 7.0]
    assert "gave up after 3 attempts" in caplog.text


def test_client_errors_are_not_retried(world: tuple[FakeWorld, str], secrets_dir: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    state, base = world
    state.failures["GET /client/v4"] = [(403, {})]
    assert run(secrets_dir, base) == 1
    assert sleeps == []
    assert "HTTP 403" in caplog.text


def test_a_failing_change_does_not_stop_the_others_and_fails_the_run(world: tuple[FakeWorld, str], secrets_dir: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    state, base = world
    state.failures["POST /client/v4"] = [(400, {})]
    assert run(secrets_dir, base) == 1
    assert len(state.rules) == 4  # 5 wanted, the first create was refused, the other four went through
    assert "1 of 5 change(s) failed" in caplog.text


def test_a_refused_pihole_login_is_a_clear_error(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    (secrets_dir / "PIHOLE_PASSWORD").write_text("wrong")
    assert run(secrets_dir, world[1]) == 1
    assert "login was refused (password incorrect)" in caplog.text


def test_a_missing_or_empty_secret_fails_cleanly(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    (secrets_dir / "CF_API_TOKEN").unlink()
    assert run(secrets_dir, world[1]) == 1
    assert "cannot read secret CF_API_TOKEN" in caplog.text
    (secrets_dir / "CF_API_TOKEN").write_text("  \n")
    assert run(secrets_dir, world[1]) == 1
    assert "secret CF_API_TOKEN is empty" in caplog.text


def test_invalid_configuration_is_rejected(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    (secrets_dir / "PIHOLE_URL").write_text("file:///etc/passwd")
    assert run(secrets_dir, world[1]) == 1
    assert "PIHOLE_URL must start with http" in caplog.text
    (secrets_dir / "PIHOLE_URL").write_text(world[1])
    assert run(secrets_dir, world[1], MIN_RECORDS="many") == 1
    assert "MIN_RECORDS must be an integer" in caplog.text


def test_no_secret_reaches_the_log_and_config_repr_hides_them(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    state, base = world
    caplog.set_level(logging.DEBUG)
    state.failures["GET /client/v4"] = [(503, {})]
    assert run(secrets_dir, base) == 0
    config = sync.Config.from_environment({"SECRETS_DIR": str(secrets_dir)})
    for text in (caplog.text, repr(config)):
        for secret in (TOKEN, PASSWORD, ACCOUNT, base):
            assert secret not in text


def test_error_bodies_that_echo_credentials_are_masked_wherever_the_length_limit_cuts(
    world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    state, base = world
    state.echo_pad = 0
    for pad in range(0, 320, 9):  # moves the echoed token across the 300-character cut
        caplog.clear()
        state.echo_pad = pad
        state.failures["GET /client/v4"] = [(403, {})]
        assert run(secrets_dir, base) == 1
        assert "HTTP 403" in caplog.text
        for secret in (TOKEN, TOKEN[:6], PASSWORD, PASSWORD[:6], base):
            assert secret not in caplog.text, (pad, secret)


def test_the_pihole_session_id_is_masked_too(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    state, base = world
    state.echo_pad = 0
    state.failures["GET /api/config/dns/hosts"] = [(400, {})]  # answered while the session is open
    assert run(secrets_dir, base) == 1
    assert "HTTP 400" in caplog.text
    assert "sid-1" not in caplog.text


def test_the_log_filter_masks_values_and_drops_tracebacks() -> None:
    masker = sync.SecretMasker()
    masker.add("super-secret", "a/b c", "ab")  # "ab" is too short to register
    assert masker.mask("x super-secret y a%2Fb%20c z a/b c ab") == "x *** y *** z *** ab"
    try:
        raise ValueError("super-secret")  # noqa: TRY301
    except ValueError:
        record = logging.LogRecord("n", logging.ERROR, __file__, 1, "token %s", ("super-secret",), sys.exc_info())
    assert masker.filter(record)
    assert record.getMessage() == "token ***"
    assert record.exc_info is None


def test_an_unexpected_exception_is_reported_by_type_only(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_: object, **__: object) -> None:
        raise RuntimeError(f"boom {TOKEN} {PASSWORD}")

    monkeypatch.setattr(sync.Synchronizer, "run", explode)
    assert run(secrets_dir, world[1]) == 1
    assert "unexpected RuntimeError" in caplog.text
    assert TOKEN not in caplog.text
    assert PASSWORD not in caplog.text


def test_a_pihole_without_a_password_needs_no_login_but_is_flagged(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    state, base = world
    state.no_password = True
    assert run(secrets_dir, base) == 0
    assert "no password is set" in caplog.text
    assert len(state.rules) == 5
    assert not any(request.startswith("DELETE /api/auth") for request in state.requests)


# --------------------------------------------------------------------------- the AAAA rule


def test_pure_builder_adds_the_aaaa_block_rule_only_when_asked() -> None:
    records = sync.parse_host_records(["10.0.0.2 b.lan a.lan", "10.0.0.3 c.lan"])
    without = sync.build_desired_rules(records, "p ", 100)
    assert list(without) == ["p 10.0.0.2", "p 10.0.0.3"]
    rules = sync.build_desired_rules(records, "p ", 100, block_aaaa=True)
    aaaa = rules["p AAAA"]
    assert (aaaa.action, aaaa.ips, aaaa.precedence) == ("block", (), 99)
    assert aaaa.hostnames == ("a.lan", "b.lan", "c.lan")
    assert aaaa.traffic == 'dns.fqdn in {"a.lan" "b.lan" "c.lan"} and dns.query_rtype == "AAAA"'
    assert sync.build_desired_rules({}, "p ", 100, block_aaaa=True) == {}


def test_a_wrong_action_or_a_block_page_makes_an_existing_rule_match_no_more() -> None:
    desired = sync.build_desired_rules(sync.parse_host_records(["10.0.0.2 a.lan"]), "p ", 100, block_aaaa=True)["p AAAA"]
    good = sync.GatewayRule.from_json({
        "id": "1", "name": "p AAAA", "traffic": desired.traffic, "enabled": True, "action": "block",
        "rule_settings": {"block_page_enabled": False}, "precedence": 99,
    })
    assert good.matches(desired)
    page = sync.GatewayRule.from_json({
        "id": "1", "name": "p AAAA", "traffic": desired.traffic, "enabled": True, "action": "block",
        "rule_settings": {"block_page_enabled": True}, "precedence": 99,
    })
    assert not page.matches(desired)
    override = sync.GatewayRule.from_json({
        "id": "1", "name": "p AAAA", "traffic": desired.traffic, "enabled": True, "action": "override",
        "rule_settings": {"override_ips": ["10.0.0.2"]}, "precedence": 99,
    })
    assert not override.matches(desired)


def test_a_rule_with_the_wrong_block_settings_is_repaired_in_place(world: tuple[FakeWorld, str], secrets_dir: Path) -> None:
    state, base = world
    assert run(secrets_dir, base) == 0
    rule_id = next(i for i, r in state.rules.items() if r["name"] == "homelab-lan AAAA")
    state.rules[rule_id]["rule_settings"] = {"block_page_enabled": True}
    state.writes.clear()
    assert run(secrets_dir, base) == 0
    assert state.writes == ["PUT homelab-lan AAAA"]
    assert state.rules[rule_id]["rule_settings"] == {"block_page_enabled": False}


def test_block_aaaa_false_removes_the_rule_and_keeps_the_overrides(world: tuple[FakeWorld, str], secrets_dir: Path) -> None:
    state, base = world
    assert run(secrets_dir, base) == 0
    state.writes.clear()
    assert run(secrets_dir, base, BLOCK_AAAA="false") == 0
    assert state.writes == ["DELETE homelab-lan AAAA"]
    assert sorted(r["name"] for r in state.rules.values()) == [
        "homelab-lan 10.10.4.60", "homelab-lan 10.10.4.61", "homelab-lan 10.10.4.62", "homelab-lan 10.10.6.6",
    ]


def test_precedence_base_below_one_is_rejected(world: tuple[FakeWorld, str], secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert run(secrets_dir, world[1], PRECEDENCE_BASE="0") == 1
    assert "PRECEDENCE_BASE must be at least 1" in caplog.text
    assert run(secrets_dir, world[1], PRECEDENCE_BASE="0", BLOCK_AAAA="false") == 0
