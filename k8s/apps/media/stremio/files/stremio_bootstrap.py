"""stremio-bootstrap: configures a freshly started Stremio setup, idempotently (run as a PostSync hook and every few minutes).

1. The streaming server (this unit's Deployment): its settings (torrent engine limits, stream cache, ...) are set through its own
   /settings API. Only keys the server reports are touched; a converged run writes nothing.
2. The Stremio ACCOUNT: addons (Torrentio, Cinemeta, subtitles, ...) live in the account, not on the server. With the account in the
   Secret `stremio-account` (STREMIO_EMAIL / STREMIO_PASSWORD) the listed addon URLs are installed; an addon whose manifest id is
   already installed under a different URL (Torrentio with another config) is replaced in place. Addons you installed yourself stay.
   Without the Secret this part is skipped (the server part still runs).

Standard library only. Config: JSON file named by $BOOTSTRAP_CONFIG. Secrets are never logged."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

API = "https://api.strem.io/api"
TIMEOUT = 30


def log(msg: str) -> None:
    print(msg, flush=True)


def request(method: str, url: str, body: Any = None, timeout: int = TIMEOUT) -> Any:
    data = None if body is None else json.dumps(body).encode()
    headers = {"Accept": "application/json", "User-Agent": "homelab-stremio-bootstrap"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310 - https/http only, from our own config
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read() or b"null")


def wait_for_server(base: str, attempts: int = 30, delay: float = 5) -> dict[str, Any] | None:
    for _ in range(attempts):
        try:
            return request("GET", f"{base}/settings")
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(delay)
    return None


def configure_server(base: str, wanted: dict[str, Any]) -> bool:
    """Make the server's settings match `wanted`. True = converged (or nothing to do)."""
    current = wait_for_server(base)
    if current is None:
        log(f"server: {base} did not answer, will retry on the next run")
        return False
    values = dict(current.get("values") or {})
    unknown = sorted(k for k in wanted if k not in values)
    for key in unknown:
        log(f"server: setting {key} is not known to this server version, skipped")
    changes = {k: v for k, v in wanted.items() if k in values and values[k] != v}
    if not changes:
        log("server: settings already as wanted")
        return True
    # The server expects the whole `values` object back (like its own web UI sends it).
    request("POST", f"{base}/settings", {**values, **changes})
    after = (request("GET", f"{base}/settings").get("values")) or {}
    still = sorted(k for k, v in changes.items() if after.get(k) != v)
    if still:
        log(f"server: not applied: {', '.join(still)}")
        return False
    log(f"server: set {', '.join(sorted(changes))}")
    return True


def api(call: str, payload: dict[str, Any]) -> Any:
    reply = request("POST", f"{API}/{call}", payload)
    if isinstance(reply, dict) and reply.get("error"):
        raise RuntimeError(f"{call}: {reply['error'].get('message', reply['error'])}")
    return (reply or {}).get("result")


def descriptor(url: str) -> dict[str, Any]:
    return {"manifest": request("GET", url), "transportUrl": url, "flags": {}}


def merge_addons(installed: list[dict[str, Any]], wanted_urls: list[str], fetch: Any = descriptor) -> tuple[list[dict[str, Any]], list[str]]:
    """The addon list after the change, and what changed. Installed addons that are not wanted stay; wanted ones are appended in
    order; an installed addon with the SAME manifest id but another URL is replaced where it stands."""
    result = list(installed)
    notes: list[str] = []
    for url in wanted_urls:
        if any(a.get("transportUrl") == url for a in result):
            continue
        new = fetch(url)
        ident = (new.get("manifest") or {}).get("id")
        same = [i for i, a in enumerate(result) if ident and (a.get("manifest") or {}).get("id") == ident]
        if same:
            result[same[0]] = new
            result = [a for i, a in enumerate(result) if i not in same[1:]]
            notes.append(f"replaced {ident}")
        else:
            result.append(new)
            notes.append(f"added {ident or url}")
    return result, notes


def configure_account(email: str, password: str, wanted_urls: list[str]) -> bool:
    key = api("login", {"type": "Login", "email": email, "password": password, "facebook": False})["authKey"]
    try:
        installed = (api("addonCollectionGet", {"type": "AddonCollectionGet", "authKey": key, "update": True}) or {}).get("addons") or []
        merged, notes = merge_addons(installed, wanted_urls)
        if not notes:
            log("account: addons already as wanted")
            return True
        api("addonCollectionSet", {"type": "AddonCollectionSet", "authKey": key, "addons": merged})
        after = (api("addonCollectionGet", {"type": "AddonCollectionGet", "authKey": key, "update": True}) or {}).get("addons") or []
        missing = [u for u in wanted_urls if not any(a.get("transportUrl") == u for a in after)]
        if missing:
            log(f"account: {len(missing)} addon(s) not installed after the update")
            return False
        log(f"account: {', '.join(notes)}")
        return True
    finally:
        try:  # do not leave a session behind on every run
            api("logout", {"type": "Logout", "authKey": key})
        except (RuntimeError, urllib.error.URLError, OSError, ValueError):
            pass


def main() -> int:
    with open(os.environ.get("BOOTSTRAP_CONFIG", "/scripts/bootstrap.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    ok = configure_server(cfg["server"]["url"].rstrip("/"), cfg["server"].get("settings") or {})
    email, password = os.environ.get("STREMIO_EMAIL", ""), os.environ.get("STREMIO_PASSWORD", "")
    if not (email and password):
        log("account: no stremio-account Secret (scripts/seal-stremio-account.py), addons are not managed")
    else:
        try:
            ok = configure_account(email, password, cfg.get("addons") or []) and ok
        except (RuntimeError, urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            log(f"account: failed: {exc}")
            ok = False
    return 0 if ok or os.environ.get("BOOTSTRAP_SOFT") else 1  # the PostSync hook must not fail the Argo CD sync


if __name__ == "__main__":
    sys.exit(main())
