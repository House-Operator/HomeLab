"""Mirror the Pi-hole local DNS records (*.lan) into Cloudflare Gateway DNS "Override" rules.

Purpose: when both Pi-holes are down the router sends all DNS to the Cloudflare Gateway resolver
(172.64.36.1). These rules let that resolver still answer the local names with the private IPs.

One rule per distinct set of target IPs (almost always one IP), named "<PREFIX><ip>[,<ip>]", traffic
`dns.fqdn in {"a.lan" "b.lan"}`, action override -> [ip...]. Only rules whose name starts with
PREFIX are ever created, changed or deleted.

One more rule, "<PREFIX>AAAA" (BLOCK_AAAA, default true), answers the AAAA (IPv6) queries of the
same names with the null answer "::" (Gateway action block, block page off). Without it Cloudflare
answers AAAA for an overridden name with NXDOMAIN, and resolvers that treat NXDOMAIN on either query
as "no such host" (musl: Alpine, busybox) fail the whole lookup; with "::" they fall back to the
IPv4 address at once. Its precedence number is lower than the overrides', so it is evaluated first.

Secrets (one file each in SECRETS_DIR, default /secrets; the mounted SealedSecret):
    CF_API_TOKEN, CF_ACCOUNT_ID, PIHOLE_PASSWORD, PIHOLE_URL (http://<address>)
Environment (plain, all optional):
    DOMAIN_SUFFIX (.lan), DRY_RUN (true: only "false" applies changes),
    RULE_PREFIX ("homelab-lan "), PRECEDENCE_BASE (5000, at least 1), MIN_RECORDS (5),
    BLOCK_AAAA (true; "false" removes the AAAA rule),
    CF_API_BASE (https://api.cloudflare.com/client/v4), SECRETS_DIR (/secrets),
    RETRY_ATTEMPTS (4), RETRY_BASE_DELAY (1 s), RETRY_MAX_DELAY (30 s)

Every HTTP call is retried with exponential backoff and jitter (1 s, 2 s, 4 s ... up to the cap) on
network errors, timeouts and HTTP 408/429/500/502/503/504; a `Retry-After` header is honoured. Any
other HTTP error (401, 403, 404, 400 ...) fails at once: retrying cannot fix it. A create that is
retried after a lost answer may leave a duplicate rule; the next run removes it (de-duplication).

Exit code 0 = in sync (or a clean dry run), 1 = any error. Nothing secret is ever logged, three
layers deep: (1) messages name the service and the operation, never a URL or a header; (2) server
answers and network errors are scrubbed of every secret (token, account id, Pi-hole password, URL
and host, session id) before they are cut to length; (3) a log filter masks the same values in
every line, and an unexpected exception is reported by type only (no traceback).
The standard library is enough, so the CronJob runs it in a plain python image.
"""

import ipaddress
import json
import logging
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Self, cast

type Json = bool | int | float | str | list[Json] | dict[str, Json] | None
type JsonObject = dict[str, Json]

HTTP_TIMEOUT_SECONDS = 20
DEFAULT_RETRY_ATTEMPTS = 4
DEFAULT_RETRY_BASE_DELAY = 1.0
DEFAULT_RETRY_MAX_DELAY = 30.0
ERROR_BODY_LIMIT = 300
RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
JITTER = random.SystemRandom()  # full-range jitter needs no reproducibility
MIN_HOST_FIELDS = 2  # "<ip> <name> [<name>...]"
MIN_CNAME_FIELDS = 2  # "<alias>,<target>[,<ttl>]"
DEFAULT_SECRETS_DIR = "/secrets"
DEFAULT_CLOUDFLARE_API = "https://api.cloudflare.com/client/v4"
RULE_DESCRIPTION = "managed by cf-gateway-dns-sync (k8s); do not edit"
AAAA_RULE_SUFFIX = "AAAA"
ACTION_OVERRIDE = "override"
ACTION_BLOCK = "block"

log = logging.getLogger("cf-gateway-dns-sync")


# --------------------------------------------------------------------------- errors


class SecretMasker(logging.Filter):
    """Replaces every registered secret with *** in whatever is logged (defence in depth).

    Besides the values themselves their URL-encoded form is masked. Error texts are also scrubbed
    with `mask()` BEFORE they are cut to a length limit, so a secret cannot be split in half.
    """

    REDACTED = "***"
    MIN_LENGTH = 4  # shorter values would garble ordinary text

    def __init__(self) -> None:
        super().__init__()
        self._secrets: set[str] = set()

    def add(self, *values: str) -> None:
        for value in values:
            if len(value) >= self.MIN_LENGTH:
                self._secrets.update({value, urllib.parse.quote(value, safe="")})

    def mask(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):  # the longest first
            text = text.replace(secret, self.REDACTED)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.mask(record.getMessage())
        record.args = None
        record.exc_info = record.exc_text = None  # tracebacks carry URLs and arguments
        return True


class SyncError(Exception):
    """Anything that must end the run with a clear message and exit code 1."""


class ConfigError(SyncError):
    """Missing or invalid configuration or secret."""


class ApiError(SyncError):
    """A Pi-hole or Cloudflare call failed, or answered something unexpected."""


# --------------------------------------------------------------------------- configuration


def _read_secret(directory: Path, name: str) -> str:
    try:
        value = (directory / name).read_text(encoding="utf-8").strip()
    except OSError as error:
        reason = error.strerror
        raise ConfigError(f"cannot read secret {name} from {directory}: {reason}") from error
    if not value:
        raise ConfigError(f"secret {name} is empty")
    return value


def _http_url(value: str, name: str) -> str:
    """Only http(s) URLs are ever opened (urllib would also accept file: and friends)."""
    if not value.startswith(("http://", "https://")):
        raise ConfigError(f"{name} must start with http:// or https://")
    return value.rstrip("/")


def _integer(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, str(default))
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from None


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, str(default))
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from None


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Exponential backoff: base, 2*base, 4*base ... capped at `max_delay`, with jitter."""

    attempts: int = DEFAULT_RETRY_ATTEMPTS
    base_delay: float = DEFAULT_RETRY_BASE_DELAY
    max_delay: float = DEFAULT_RETRY_MAX_DELAY

    def __post_init__(self) -> None:
        if self.attempts < 1 or self.base_delay < 0 or self.max_delay < self.base_delay:
            raise ConfigError("retry policy: need attempts >= 1 and 0 <= base delay <= max delay")

    def delay(self, attempt: int, hint: float | None = None) -> float:
        """Seconds to wait after the failed attempt number `attempt` (1-based)."""
        if hint is not None:  # the server said how long to wait (Retry-After)
            return min(self.max_delay, hint)
        backoff = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
        return backoff * JITTER.uniform(0.5, 1.0)


@dataclass(frozen=True, slots=True)
class Config:
    """Everything the run needs. Secrets are left out of repr() so they cannot leak by accident."""

    cloudflare_token: str = field(repr=False)
    cloudflare_account: str = field(repr=False)
    pihole_password: str = field(repr=False)
    pihole_url: str = field(repr=False)
    cloudflare_api: str = DEFAULT_CLOUDFLARE_API
    domain_suffix: str = ".lan"
    rule_prefix: str = "homelab-lan "
    precedence_base: int = 5000
    min_records: int = 5
    block_aaaa: bool = True
    dry_run: bool = True
    retry: RetryPolicy = field(default_factory=RetryPolicy)

    def __post_init__(self) -> None:
        if self.block_aaaa and self.precedence_base < 1:
            raise ConfigError("PRECEDENCE_BASE must be at least 1 (the AAAA rule is just below)")

    def secret_values(self) -> tuple[str, ...]:
        """Everything that must never be logged (the Pi-hole host counts: its URL is secret)."""
        host = urllib.parse.urlsplit(self.pihole_url).netloc
        return (
            self.cloudflare_token,
            self.cloudflare_account,
            self.pihole_password,
            self.pihole_url,
            host,
        )

    @classmethod
    def from_environment(cls, env: Mapping[str, str]) -> Self:
        secrets = Path(env.get("SECRETS_DIR", DEFAULT_SECRETS_DIR))
        return cls(
            cloudflare_token=_read_secret(secrets, "CF_API_TOKEN"),
            cloudflare_account=_read_secret(secrets, "CF_ACCOUNT_ID"),
            pihole_password=_read_secret(secrets, "PIHOLE_PASSWORD"),
            pihole_url=_http_url(_read_secret(secrets, "PIHOLE_URL"), "PIHOLE_URL"),
            cloudflare_api=_http_url(env.get("CF_API_BASE", DEFAULT_CLOUDFLARE_API), "CF_API_BASE"),
            domain_suffix=env.get("DOMAIN_SUFFIX", ".lan").lower(),
            rule_prefix=env.get("RULE_PREFIX", "homelab-lan "),
            precedence_base=_integer(env, "PRECEDENCE_BASE", 5000),
            min_records=_integer(env, "MIN_RECORDS", 5),
            block_aaaa=env.get("BLOCK_AAAA", "true").lower() != "false",
            dry_run=env.get("DRY_RUN", "true").lower() != "false",  # fail safe: dry unless "false"
            retry=RetryPolicy(
                attempts=_integer(env, "RETRY_ATTEMPTS", DEFAULT_RETRY_ATTEMPTS),
                base_delay=_number(env, "RETRY_BASE_DELAY", DEFAULT_RETRY_BASE_DELAY),
                max_delay=_number(env, "RETRY_MAX_DELAY", DEFAULT_RETRY_MAX_DELAY),
            ),
        )


# --------------------------------------------------------------------------- JSON helpers


def _object(value: Json, where: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ApiError(f"unexpected answer ({where}): expected an object")
    return cast(JsonObject, value)


def _array(value: Json, where: str) -> list[Json]:
    if not isinstance(value, list):
        raise ApiError(f"unexpected answer ({where}): expected a list")
    return value


def _text(value: Json, where: str) -> str:
    if not isinstance(value, str):
        raise ApiError(f"unexpected answer ({where}): expected a string")
    return value


def _strings(value: Json, where: str) -> list[str]:
    return [_text(item, where) for item in _array(value, where)]


# --------------------------------------------------------------------------- HTTP


class TransientError(ApiError):
    """Worth a retry: network trouble, a timeout, HTTP 408/429/5xx (`retry_after` = server hint)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _retry_after(error: urllib.error.HTTPError) -> float | None:
    """The `Retry-After` header in seconds (the HTTP-date form is ignored)."""
    try:
        return max(0.0, float(error.headers.get("Retry-After", "")))
    except ValueError:
        return None


def _unchanged(text: str) -> str:
    return text


class JsonHttp:
    """JSON over HTTP for one service, with retries.

    Errors never contain the URL, and whatever the server answered (an error body may echo a
    header) or the network layer reported (it may name the host) goes through `redact` first.
    """

    def __init__(
        self,
        service: str,
        retry: RetryPolicy | None = None,
        timeout: float = HTTP_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] | None = None,
        redact: Callable[[str], str] = _unchanged,
    ) -> None:
        self._service = service
        self._retry = retry or RetryPolicy()
        self._timeout = timeout
        self._sleep = sleep or time.sleep
        self._redact = redact

    def request(
        self,
        method: str,
        url: str,
        operation: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: Json = None,
    ) -> Json:
        request = urllib.request.Request(  # noqa: S310 (the scheme is checked in _http_url)
            url,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        what = f"{self._service}: {operation}"
        attempts = self._retry.attempts
        for attempt in range(1, attempts + 1):
            try:
                raw = self._send(request, what)
            except TransientError as error:
                if attempt == attempts:
                    raise ApiError(f"{error} (gave up after {attempts} attempts)") from None
                delay = self._retry.delay(attempt, error.retry_after)
                log.warning("%s (attempt %d/%d); retry in %.1fs", error, attempt, attempts, delay)
                self._sleep(delay)
            else:
                return self._decode(raw, what)
        raise AssertionError("unreachable: the loop returns or raises")  # pragma: no cover

    def _send(self, request: urllib.request.Request, what: str) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as error:
            # scrub first, cut second: a secret must not be split by the length limit
            detail = self._redact(error.read().decode(errors="replace"))[:ERROR_BODY_LIMIT]
            message = f"{what} failed with HTTP {error.code}: {detail}"
            if error.code in RETRYABLE_STATUS:
                raise TransientError(message, _retry_after(error)) from None
            raise ApiError(message) from None
        except urllib.error.URLError as error:
            raise TransientError(f"{what} failed: {self._redact(str(error.reason))}") from None
        except TimeoutError:
            raise TransientError(f"{what} timed out after {self._timeout:g}s") from None

    @staticmethod
    def _decode(raw: bytes, what: str) -> Json:
        try:
            return cast(Json, json.loads(raw)) if raw else None
        except json.JSONDecodeError:
            raise ApiError(f"{what} answered something that is not JSON") from None


# --------------------------------------------------------------------------- Pi-hole

type IpSet = frozenset[ipaddress.IPv4Address]


def _dns_name(raw: str) -> str:
    return raw.strip().lower().rstrip(".")


def parse_host_records(lines: Sequence[str]) -> dict[str, IpSet]:
    """`dns.hosts` lines ("<ip> <name> [<name>...]") -> {name: ips}.

    A name listed more than once (same or different IP) becomes ONE entry with all its IPs. IPv6 and
    malformed lines are skipped.
    """
    collected: dict[str, set[ipaddress.IPv4Address]] = {}
    for line in lines:
        fields = line.split()
        if len(fields) < MIN_HOST_FIELDS:
            continue
        try:
            address = ipaddress.IPv4Address(fields[0])
        except ipaddress.AddressValueError:
            continue
        for name in fields[1:]:
            collected.setdefault(_dns_name(name), set()).add(address)
    return {name: frozenset(ips) for name, ips in collected.items()}


def resolve_cnames(lines: Sequence[str], records: Mapping[str, IpSet]) -> dict[str, IpSet]:
    """`dns.cnameRecords` lines ("<alias>,<target>[,<ttl>]") whose target is a local host record."""
    resolved: dict[str, IpSet] = {}
    for line in lines:
        fields = [_dns_name(part) for part in line.split(",")]
        if len(fields) < MIN_CNAME_FIELDS:
            continue
        alias, target = fields[0], fields[1]
        if target in records:
            resolved[alias] = resolved.get(alias, frozenset()) | records[target]
        else:
            log.info("skip CNAME %s -> %s (the target is not a local host record)", alias, target)
    return resolved


class PiHoleClient:
    """Read-only client of the Pi-hole v6 API (login, two config reads, logout)."""

    def __init__(
        self, http: JsonHttp, base_url: str, password: str, masker: SecretMasker | None = None
    ) -> None:
        self._http = http
        self._base = base_url
        self._password = password
        self._masker = masker or SecretMasker()

    @contextmanager
    def _session(self) -> Generator[dict[str, str]]:
        answer = _object(
            self._http.request(
                "POST", f"{self._base}/api/auth", "login", body={"password": self._password}
            ),
            "login",
        )
        session = _object(answer.get("session"), "login session")
        sid = session.get("sid")
        if isinstance(sid, str) and sid:
            self._masker.add(sid)  # the session id is a credential too
            headers = {"sid": sid}
        elif session.get("valid") is True:
            # a Pi-hole without a web password needs no login: it answers "valid" without a sid
            log.warning("Pi-hole: no password is set, so its API is open (set one)")
            headers = {}
        else:
            reason = self._masker.mask(str(session.get("message") or "no reason given"))
            raise ApiError(f"Pi-hole: login was refused ({reason}); check PIHOLE_PASSWORD")
        try:
            yield headers
        finally:
            if headers:
                self._logout(headers)

    def _logout(self, headers: Mapping[str, str]) -> None:
        try:
            self._http.request("DELETE", f"{self._base}/api/auth", "logout", headers=headers)
        except ApiError:
            # A failed logout must not fail the run: the records are already read and the
            # Pi-hole session expires on its own. The error text is dropped on purpose (it
            # names the host).
            log.warning("Pi-hole: logout failed (ignored)")

    def _dns_setting(self, headers: Mapping[str, str], key: str) -> list[str]:
        answer = self._http.request(
            "GET", f"{self._base}/api/config/dns/{key}", f"read dns.{key}", headers=headers
        )
        config = _object(_object(answer, key).get("config"), key)
        dns = _object(config.get("dns"), key)
        return _strings(dns.get(key), f"dns.{key}")

    def local_records(self, suffix: str) -> dict[str, IpSet]:
        """{name: ips} of every local record (host records + resolvable CNAMEs) ending in `suffix`.

        Exactly what the Pi-hole answers today: a record deleted there is simply absent here.
        """
        with self._session() as headers:
            hosts = self._dns_setting(headers, "hosts")
            cnames = self._dns_setting(headers, "cnameRecords")
        records = parse_host_records(hosts)
        for alias, ips in resolve_cnames(cnames, records).items():
            records[alias] = records.get(alias, frozenset()) | ips
        return {name: ips for name, ips in records.items() if name.endswith(suffix)}


# --------------------------------------------------------------------------- rules


@dataclass(frozen=True, slots=True)
class DesiredRule:
    """A rule that must exist: an override to a set of IPs (`ips` is sorted, so it is comparable),
    or, with `record_type` set, a null-answer block of that query type for the same names."""

    name: str
    ips: tuple[str, ...]
    hostnames: tuple[str, ...]
    precedence: int
    action: str = ACTION_OVERRIDE
    record_type: str = ""

    @property
    def traffic(self) -> str:
        quoted = " ".join(f'"{hostname}"' for hostname in self.hostnames)
        expression = f"dns.fqdn in {{{quoted}}}"
        if self.record_type:
            expression += f' and dns.query_rtype == "{self.record_type}"'
        return expression


@dataclass(frozen=True, slots=True)
class GatewayRule:
    """A rule as Cloudflare reports it."""

    rule_id: str
    name: str
    traffic: str
    enabled: bool
    action: str
    override_ips: tuple[str, ...]
    block_page: bool
    precedence: int | None

    @classmethod
    def from_json(cls, raw: Json) -> Self:
        rule = _object(raw, "gateway rule")
        settings = _object(rule.get("rule_settings") or {}, "rule_settings")
        override = settings.get("override_ips")
        precedence = rule.get("precedence")
        return cls(
            rule_id=_text(rule.get("id"), "rule id"),
            name=_text(rule.get("name"), "rule name"),
            traffic=str(rule.get("traffic") or ""),
            enabled=rule.get("enabled") is True,
            action=str(rule.get("action") or ""),
            override_ips=tuple(sorted(_strings(override, "override_ips"))) if override else (),
            block_page=settings.get("block_page_enabled") is True,
            precedence=precedence if isinstance(precedence, int) else None,
        )

    def matches(self, desired: DesiredRule) -> bool:
        return (
            self.enabled
            and self.action == desired.action
            and self.traffic == desired.traffic
            and self.override_ips == desired.ips
            and not self.block_page
        )


def build_desired_rules(
    records: Mapping[str, IpSet], prefix: str, precedence_base: int, *, block_aaaa: bool = False
) -> dict[str, DesiredRule]:
    """One override rule per distinct IP set, in IP order (which also fixes the precedence).

    Names that resolve to the same IPs share a rule, so every name appears in exactly one of them.
    With `block_aaaa` one more rule answers the AAAA queries of all these names with the null
    answer; its precedence number is `precedence_base - 1`, so it is evaluated before the overrides.
    """
    names_by_ips: dict[tuple[str, ...], list[str]] = {}
    for name, ips in records.items():
        key = tuple(str(ip) for ip in sorted(ips))
        names_by_ips.setdefault(key, []).append(name)
    ordered = sorted(names_by_ips, key=lambda ips: [ipaddress.IPv4Address(ip) for ip in ips])
    desired: dict[str, DesiredRule] = {}
    for index, ips in enumerate(ordered):
        rule = DesiredRule(
            name=f"{prefix}{','.join(ips)}",
            ips=ips,
            hostnames=tuple(sorted(names_by_ips[ips])),
            precedence=precedence_base + index,
        )
        desired[rule.name] = rule
    if block_aaaa and records:
        aaaa = DesiredRule(
            name=f"{prefix}{AAAA_RULE_SUFFIX}",
            ips=(),
            hostnames=tuple(sorted(records)),
            precedence=precedence_base - 1,
            action=ACTION_BLOCK,
            record_type="AAAA",
        )
        desired[aaaa.name] = aaaa
    return desired


class Action(StrEnum):
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    DELETE = "DELETE"


@dataclass(frozen=True, slots=True)
class Change:
    action: Action
    name: str
    desired: DesiredRule | None = None
    existing: GatewayRule | None = None
    reason: str = ""

    def describe(self) -> str:
        text = f"{self.action} {self.name}"
        if self.desired is not None:
            text += f": {self.desired.traffic}"
        return f"{text} ({self.reason})" if self.reason else text


def _plan_wanted(rule: DesiredRule, candidates: Sequence[GatewayRule]) -> list[Change]:
    """Bring ONE desired rule in line; every other rule with the same name is a duplicate."""
    if not candidates:
        return [Change(Action.CREATE, rule.name, desired=rule)]
    keeper = next((c for c in candidates if c.matches(rule)), candidates[0])
    changes = [] if keeper.matches(rule) else [
        Change(Action.UPDATE, rule.name, desired=rule, existing=keeper)
    ]
    changes.extend(
        Change(Action.DELETE, rule.name, existing=extra, reason="duplicate")
        for extra in candidates
        if extra is not keeper
    )
    return changes


def plan_changes(
    desired: Mapping[str, DesiredRule], existing: Sequence[GatewayRule]
) -> list[Change]:
    """Creates/updates (plus duplicate removal) in rule order, then the deletes of stale rules.

    A rule is stale when nothing wants its name any more (no Pi-hole record maps to it, or the AAAA
    rule was switched off): that is how everything removed from the Pi-hole leaves Cloudflare.
    """
    by_name: dict[str, list[GatewayRule]] = {}
    for rule in existing:
        by_name.setdefault(rule.name, []).append(rule)
    changes: list[Change] = []
    for rule in desired.values():
        changes.extend(_plan_wanted(rule, by_name.get(rule.name, [])))
    changes.extend(
        Change(Action.DELETE, name, existing=stale, reason="no longer wanted")
        for name in sorted(by_name)
        if name not in desired
        for stale in by_name[name]
    )
    return changes


class CloudflareGateway:
    """The Gateway rules of one account, restricted to the rules this job owns (name prefix)."""

    def __init__(self, http: JsonHttp, api_base: str, account: str, token: str) -> None:
        self._http = http
        self._rules_url = f"{api_base}/accounts/{account}/gateway/rules"
        self._headers = {"Authorization": f"Bearer {token}"}

    def _call(self, method: str, operation: str, *, rule_id: str = "", body: Json = None) -> Json:
        url = f"{self._rules_url}/{rule_id}" if rule_id else self._rules_url
        answer = self._http.request(method, url, operation, headers=self._headers, body=body)
        if isinstance(answer, dict) and answer.get("success") is False:
            errors = answer.get("errors")
            detail = "; ".join(
                f"{error.get('code')}: {error.get('message')}"
                for error in (errors if isinstance(errors, list) else [])
                if isinstance(error, dict)
            )
            raise ApiError(f"Cloudflare: {operation} was rejected: {detail or 'no detail'}")
        return answer

    def owned_rules(self, prefix: str) -> list[GatewayRule]:
        """Every rule of the account whose name starts with `prefix` (duplicates included)."""
        answer = _object(self._call("GET", "list Gateway rules"), "rule list")
        items = _array(answer.get("result") or [], "result")
        rules = (GatewayRule.from_json(item) for item in items)
        return [rule for rule in rules if rule.name.startswith(prefix)]

    @staticmethod
    def _body(rule: DesiredRule, precedence: int) -> JsonObject:
        settings: JsonObject = (
            {"block_page_enabled": False}  # null answer (0.0.0.0 / ::), not a block page
            if rule.action == ACTION_BLOCK
            else {"override_ips": list(rule.ips)}
        )
        return {
            "name": rule.name,
            "description": RULE_DESCRIPTION,
            "enabled": True,
            "action": rule.action,
            "filters": ["dns"],
            "traffic": rule.traffic,
            "rule_settings": settings,
            "precedence": precedence,
        }

    def apply(self, change: Change) -> None:
        operation = f"{change.action.lower()} rule {change.name}"
        desired, existing = change.desired, change.existing
        if change.action is Action.DELETE and existing is not None:
            self._call("DELETE", operation, rule_id=existing.rule_id)
        elif change.action is Action.CREATE and desired is not None:
            self._call("POST", operation, body=self._body(desired, desired.precedence))
        elif change.action is Action.UPDATE and desired is not None and existing is not None:
            keep = existing.precedence
            precedence = desired.precedence if keep is None else keep
            self._call(
                "PUT", operation, rule_id=existing.rule_id, body=self._body(desired, precedence)
            )
        else:  # a programming error, not an environment problem
            raise ApiError(f"cannot apply an incomplete change: {change.action} {change.name}")


# --------------------------------------------------------------------------- orchestration


class Synchronizer:
    """Reads the Pi-hole records, plans the Cloudflare changes, applies them (unless dry run)."""

    def __init__(self, config: Config, pihole: PiHoleClient, gateway: CloudflareGateway) -> None:
        self._config = config
        self._pihole = pihole
        self._gateway = gateway

    def run(self) -> None:
        config = self._config
        records = self._pihole.local_records(config.domain_suffix)
        log.info("Pi-hole: %d records ending in %s", len(records), config.domain_suffix)
        if len(records) < config.min_records:
            raise SyncError(
                f"only {len(records)} records (< MIN_RECORDS={config.min_records}); "
                "refusing to change Cloudflare"
            )
        desired = build_desired_rules(
            records, config.rule_prefix, config.precedence_base, block_aaaa=config.block_aaaa
        )
        changes = plan_changes(desired, self._gateway.owned_rules(config.rule_prefix))
        for change in changes:
            log.info("%s", change.describe())
        failed = 0 if config.dry_run else self._apply(changes)
        mode = "DRY RUN (nothing written)" if config.dry_run else "applied"
        log.info("done: %d wanted rules, %d change(s), %s", len(desired), len(changes), mode)
        if failed:
            raise SyncError(f"{failed} of {len(changes)} change(s) failed")

    def _apply(self, changes: Sequence[Change]) -> int:
        """Apply every change even if one fails (one bad rule must not block the rest)."""
        failed = 0
        for change in changes:
            try:
                self._gateway.apply(change)
            except ApiError as error:
                failed += 1
                # logging.error on purpose: a traceback adds nothing (the message names the call)
                log.error("%s", error)  # noqa: TRY400
        return failed


def main(env: Mapping[str, str] | None = None) -> int:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(message)s")
    masker = SecretMasker()
    for handler in logging.getLogger().handlers:  # a handler filter also covers other loggers
        handler.addFilter(masker)
    try:
        config = Config.from_environment(os.environ if env is None else env)
        masker.add(*config.secret_values())
        Synchronizer(
            config,
            PiHoleClient(
                JsonHttp("Pi-hole", config.retry, redact=masker.mask),
                config.pihole_url,
                config.pihole_password,
                masker,
            ),
            CloudflareGateway(
                JsonHttp("Cloudflare", config.retry, redact=masker.mask),
                config.cloudflare_api,
                config.cloudflare_account,
                config.cloudflare_token,
            ),
        ).run()
    except SyncError as error:
        log.error("%s", error)  # noqa: TRY400 (a traceback adds nothing: the message is complete)
        return 1
    except Exception as error:
        # last resort: report the type only, a traceback could print a secret
        log.error("unexpected %s (details withheld: they could hold secrets)", type(error).__name__)  # noqa: TRY400
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
