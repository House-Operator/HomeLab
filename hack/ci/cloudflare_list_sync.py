"""Keep the Cloudflare IP list `trusted_sources` equal to what UptimeRobot and GitHub publish.

The WAF rule trusts `ip.src in $trusted_sources` for UptimeRobot probes and for GitHub's push
webhooks (see docs/ci.md). Those publishers change their addresses now and then, so a daily
workflow rebuilds the list from the sources declared in ci/cloudflare-list-sources.yaml (a plain
text file of addresses or a JSON document; add a source there, no code change needed).

Inputs (environment): CLOUDFLARE_API_TOKEN (Account Filter Lists: Edit, from Vault);
CLOUDFLARE_ACCOUNT_ID (Vault key account_id next to the token: a token limited to Filter Lists
cannot discover its account);
optional CLOUDFLARE_SOURCES_FILE (default ci/cloudflare-list-sources.yaml in this repository).

Failing safe is the point: an empty or truncated list blocks every monitor and webhook, so a
source that is unreachable, too small or malformed, a result that would shrink the list by more
than half, or an upload that Cloudflare rejects leaves the list untouched and fails the run.
Nothing is written when nothing changed.
"""

from __future__ import annotations

import ipaddress
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast

from github import Environment, GitHubError
from report import Sanitizer, WorkflowOutput

API = "https://api.cloudflare.com/client/v4"
DEFAULT_SOURCES = Path(__file__).resolve().parents[2] / "ci" / "cloudflare-list-sources.yaml"
FORMATS = ("lines", "json")

MAX_ITEMS = 10_000  # Cloudflare Free: one list, 10,000 items
SHRINK_LIMIT = 0.5  # refuse a replacement smaller than half of what is there
MAX_BODY = 5_000_000
TIMEOUT = 30.0
POLL_SECONDS = 3.0
POLL_ATTEMPTS = 40
SHOW = 8  # addresses listed per added/removed group in the log

# Cloudflare list limits for ranges: IPv4 /8-/32, IPv6 /12-/64 (single addresses are always fine).
V4_MIN_PREFIX = 8
V6_MIN_PREFIX = 12
V6_MAX_PREFIX = 64
PAGE = 500


class SyncError(Exception):
    """A rule was violated or a service answered unexpectedly; the message is safe to print."""


class Http(Protocol):
    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> tuple[int, str]:
        """Return (HTTP status, body text); raise SyncError when there is no answer."""
        raise NotImplementedError


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:  # noqa: ARG002
        return None


class UrllibHttp:
    """The real transport: https only, no redirects, bounded body."""

    def __init__(self, timeout: float = TIMEOUT) -> None:
        self._timeout = timeout
        self._opener = urllib.request.build_opener(NoRedirect)

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> tuple[int, str]:
        if not url.startswith("https://"):
            raise SyncError("only https URLs are used")
        request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)  # noqa: S310 - https only
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw, status = response.read(MAX_BODY + 1), response.status
        except urllib.error.HTTPError as error:
            raw, status = error.read(MAX_BODY + 1), error.code
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise SyncError(
                f"{method} {url.split('?', 1)[0]} failed: {type(error).__name__}"
            ) from None
        if len(raw) > MAX_BODY:
            raise SyncError(f"{method} {url.split('?', 1)[0]}: response too large")
        return status, raw.decode("utf-8", errors="replace")


def canonical(text: str) -> str:
    """One spelling per address or range; SyncError if Cloudflare would not accept it."""
    try:
        network = ipaddress.ip_network(text.strip(), strict=False)
    except ValueError:
        raise SyncError(f"not an IP address or range: {text.strip()[:60]!r}") from None
    if network.prefixlen == network.max_prefixlen:
        return str(network.network_address)
    if network.version == 4 and network.prefixlen < V4_MIN_PREFIX:  # noqa: PLR2004
        raise SyncError(f"IPv4 range too large for a list (/8 to /32): {network}")
    if network.version == 6 and not V6_MIN_PREFIX <= network.prefixlen <= V6_MAX_PREFIX:  # noqa: PLR2004
        raise SyncError(f"IPv6 range outside /12 to /64: {network}")
    return str(network)


@dataclass(frozen=True)
class Source:
    """One publisher of addresses, as declared in the sources file."""

    name: str  # the comment on each of its entries in the list
    url: str
    format: str  # `lines` (one address or range per line) or `json`
    min_entries: int  # fewer means a broken download, not a real change
    path: str = ""  # `json` only: dotted key path to the list of strings, e.g. `hooks`


@dataclass(frozen=True)
class Config:
    list_name: str
    sources: tuple[Source, ...]


def _text(entry: dict[str, Any], key: str, where: str, *, required: bool = True) -> str:
    value = entry.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()):
        raise SyncError(f"{where}: `{key}` must be a non-empty string")
    return value.strip()


def parse_config(document: object) -> Config:
    """Validate the parsed YAML; every mistake names the entry so the file is easy to fix."""
    if not isinstance(document, dict):
        raise SyncError("sources file: expected a mapping with `list` and `sources`")
    mapping = cast("dict[str, Any]", document)
    list_name = _text(mapping, "list", "sources file")
    raw: Any = mapping.get("sources")
    if not isinstance(raw, list) or not raw:
        raise SyncError("sources file: `sources` must be a non-empty list")
    sources: list[Source] = []
    for index, item in enumerate(cast("list[Any]", raw), 1):
        where = f"sources file, source #{index}"
        if not isinstance(item, dict):
            raise SyncError(f"{where}: expected a mapping")
        entry = cast("dict[str, Any]", item)
        name = _text(entry, "name", where)
        where = f"sources file, source {name!r}"
        unknown = set(entry) - {"name", "url", "format", "min_entries", "path"}
        if unknown:
            raise SyncError(f"{where}: unknown keys {sorted(unknown)}")
        url = _text(entry, "url", where)
        if not url.startswith("https://"):
            raise SyncError(f"{where}: `url` must be https")
        fmt = _text(entry, "format", where)
        if fmt not in FORMATS:
            raise SyncError(f"{where}: `format` must be one of {FORMATS}")
        minimum: Any = entry.get("min_entries", 1)
        if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
            raise SyncError(f"{where}: `min_entries` must be a positive integer")
        path = _text(entry, "path", where, required=fmt == "json")
        if fmt == "lines" and path:
            raise SyncError(f"{where}: `path` only applies to the json format")
        sources.append(Source(name, url, fmt, minimum, path))
    names = [source.name for source in sources]
    if len(set(names)) != len(names):
        raise SyncError("sources file: source names must be unique")
    return Config(list_name, tuple(sources))


def load_config(path: Path) -> Config:
    from ruamel.yaml import YAML, YAMLError  # noqa: PLC0415 - only this entry point needs it

    try:
        document: object = YAML(typ="safe").load(path.read_text(encoding="utf-8"))  # pyright: ignore[reportUnknownMemberType]
        return parse_config(document)
    except (OSError, YAMLError) as error:
        raise SyncError(f"cannot read {path.name}: {type(error).__name__}") from None


def extract(source: Source, text: str) -> list[str]:
    if source.format == "lines":
        return [
            line.split("#", 1)[0].strip()
            for line in text.splitlines()
            if line.split("#", 1)[0].strip()
        ]
    try:
        node: Any = json.loads(text)
        for key in source.path.split("."):
            node = node[key]
    except (ValueError, KeyError, TypeError):
        raise SyncError(f"{source.name}: no `{source.path}` in the response") from None
    if not isinstance(node, list) or not all(
        isinstance(item, str) for item in cast("list[Any]", node)
    ):
        raise SyncError(f"{source.name}: `{source.path}` is not a list of strings")
    return cast("list[str]", node)


def fetch(source: Source, http: Http) -> dict[str, str]:
    accept = "application/json" if source.format == "json" else "text/plain"
    status, text = http.request("GET", source.url, {"User-Agent": "homelab-ci", "Accept": accept})
    if status != 200:  # noqa: PLR2004
        raise SyncError(f"{source.name}: HTTP {status}")
    try:
        found = {canonical(item): source.name for item in extract(source, text)}
    except SyncError as error:
        raise SyncError(f"{source.name}: {error}") from None
    if len(found) < source.min_entries:
        raise SyncError(
            f"{source.name}: only {len(found)} entries (expected {source.min_entries}+)"
        )
    return found


def wanted(config: Config, http: Http) -> dict[str, str]:
    """address -> comment, from every source (an address in two sources keeps the first one)."""
    desired: dict[str, str] = {}
    for source in config.sources:
        for address, comment in fetch(source, http).items():
            desired.setdefault(address, comment)
    if len(desired) > MAX_ITEMS:
        raise SyncError(f"{len(desired)} entries exceed the list limit of {MAX_ITEMS}")
    return desired


@dataclass
class Cloudflare:
    """The few Lists API calls we need. The token is held privately and is not part of repr()."""

    http: Http
    token: str = field(repr=False)
    sleep: Callable[[float], None] = time.sleep

    def _call(self, method: str, path: str, payload: object = None) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "User-Agent": "homelab-ci",
        }
        body = None if payload is None else json.dumps(payload).encode()
        status, text = self.http.request(method, f"{API}{path}", headers, body)
        try:
            data: Any = json.loads(text) if text else {}
        except ValueError:
            raise SyncError(
                f"Cloudflare {method} {path.split('?', 1)[0]}: HTTP {status}, not JSON"
            ) from None
        if not isinstance(data, dict):
            raise SyncError(f"Cloudflare {method} {path.split('?', 1)[0]}: unexpected response")
        reply = cast("dict[str, Any]", data)
        if status >= 400 or not reply.get("success", False):  # noqa: PLR2004
            problems: list[Any] = reply.get("errors") or []
            errors = "; ".join(
                str(cast("dict[str, Any]", e).get("message", e))
                for e in problems
                if isinstance(e, dict)
            )
            raise SyncError(
                f"Cloudflare {method} {path.split('?', 1)[0]}: HTTP {status} {errors}".strip()
            )
        return reply

    def account_id(self) -> str:
        accounts = self._call("GET", "/accounts?per_page=5")["result"]
        if len(accounts) != 1:
            raise SyncError(
                f"the token can list {len(accounts)} accounts (a token limited to Filter Lists "
                "cannot list any): set CLOUDFLARE_ACCOUNT_ID (Vault key account_id)"
            )
        return str(accounts[0]["id"])

    def list_id(self, account: str, name: str) -> str:
        for entry in self._call("GET", f"/accounts/{account}/rules/lists")["result"]:
            if entry.get("name") == name:
                if entry.get("kind") != "ip":
                    raise SyncError(f"list {name} is a {entry.get('kind')} list, not an IP list")
                return str(entry["id"])
        raise SyncError(f"no list named {name} in the account (create it once, type IP)")

    def items(self, account: str, list_id: str) -> dict[str, str]:
        found: dict[str, str] = {}
        cursor = ""
        while True:
            suffix = f"&cursor={cursor}" if cursor else ""
            data = self._call(
                "GET", f"/accounts/{account}/rules/lists/{list_id}/items?per_page={PAGE}{suffix}"
            )
            for item in data["result"]:
                found[canonical(item["ip"])] = str(item.get("comment") or "")
            info: dict[str, Any] = data.get("result_info") or {}
            cursors: dict[str, Any] = info.get("cursors") or {}
            cursor = str(cursors.get("after") or "")
            if not cursor:
                return found

    def replace(self, account: str, list_id: str, desired: Mapping[str, str]) -> str:
        payload = [{"ip": ip, "comment": comment} for ip, comment in sorted(desired.items())]
        return str(
            self._call("PUT", f"/accounts/{account}/rules/lists/{list_id}/items", payload)[
                "result"
            ]["operation_id"]
        )

    def wait(self, account: str, operation: str) -> None:
        for _ in range(POLL_ATTEMPTS):
            result = self._call(
                "GET", f"/accounts/{account}/rules/lists/bulk_operations/{operation}"
            )["result"]
            status = result.get("status")
            if status == "completed":
                return
            if status == "failed":
                raise SyncError(
                    f"Cloudflare could not apply the list: {str(result.get('error'))[:200]}"
                )
            self.sleep(POLL_SECONDS)
        raise SyncError("Cloudflare did not finish applying the list in time")


def describe(label: str, addresses: set[str]) -> str:
    shown = ", ".join(sorted(addresses)[:SHOW])
    more = f" (+{len(addresses) - SHOW} more)" if len(addresses) > SHOW else ""
    return f"{label} {len(addresses)}: {shown}{more}"


def sync(
    cloudflare: Cloudflare, http: Http, config: Config, account: str, output: WorkflowOutput
) -> None:
    list_name = config.list_name
    desired = wanted(config, http)
    account = account or cloudflare.account_id()
    list_id = cloudflare.list_id(account, list_name)
    current = cloudflare.items(account, list_id)
    added, removed = set(desired) - set(current), set(current) - set(desired)
    recommented = {ip for ip in set(desired) & set(current) if desired[ip] != current[ip]}
    if not (added or removed or recommented):
        output.notice(f"{list_name} is up to date ({len(current)} entries)")
        return
    if current and len(desired) < len(current) * SHRINK_LIMIT:
        raise SyncError(
            f"refusing to shrink {list_name} from {len(current)} to {len(desired)} entries"
            " (check the sources)"
        )
    operation = cloudflare.replace(account, list_id, desired)
    cloudflare.wait(account, operation)
    output.notice(f"{list_name}: {len(current)} -> {len(desired)} entries")
    for label, group in (("added", added), ("removed", removed), ("comment changed", recommented)):
        if group:
            output.notice(describe(label, group))


def main(
    env: Mapping[str, str] | None = None,
    http: Http | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    environment = Environment(os.environ if env is None else env)
    sanitizer = Sanitizer()
    output = WorkflowOutput(sanitizer)
    try:
        token = environment.require("CLOUDFLARE_API_TOKEN")
        sanitizer.register(token)
        http = http or UrllibHttp()
        cloudflare = Cloudflare(http, token, sleep)
        config = load_config(Path(environment.get("CLOUDFLARE_SOURCES_FILE", str(DEFAULT_SOURCES))))
        sync(cloudflare, http, config, environment.get("CLOUDFLARE_ACCOUNT_ID"), output)
    except (SyncError, GitHubError) as error:
        output.error(str(error))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
