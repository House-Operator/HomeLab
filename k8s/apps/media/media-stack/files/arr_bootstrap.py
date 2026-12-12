#!/usr/bin/env python3
"""Idempotent wiring of the media stack, run by the `arr-bootstrap` CronJob (stdlib only, no state, safe to run any time).

Declarative: it reads /config/bootstrap.json (rendered from `bootstrap` in values.yaml) and makes the live apps match it:

  qBittorrent  preferences (save paths, automatic torrent management, seeding limits) and the categories tv/movies
  Sonarr/Radarr  root folders, Media Management (copyUsingHardlinks), the qBittorrent download client with its category
  Prowlarr     the FlareSolverr proxy (tag), the Sonarr/Radarr applications, the public indexers

An object is only written when it differs, so a converged run changes nothing. Secrets are never printed; the apps mask them
when they are read back, so a masked field is not compared (set ARR_BOOTSTRAP_FORCE=1 to rewrite after rotating an API key).
A public indexer that cannot be created (site down/blocked) is only a warning. Exit code 1 if any target failed, so the Job (and the alert on it) shows it; the other targets are still processed.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

MASK = "********"
Json = Any


class ApiError(RuntimeError):
    pass


class Client:
    """Tiny JSON HTTP client. `writes` counts mutating calls (tests assert convergence = 0)."""

    def __init__(self, base: str, api_key: str = "", prefix: str = "") -> None:
        self.base, self.api_key, self.prefix = base.rstrip("/"), api_key, prefix
        self.writes = 0

    def call(self, method: str, path: str, body: Json = None, form: dict[str, str] | None = None, query: str = "") -> Json:
        url = f"{self.base}{self.prefix}{path}{query}"
        data, headers = None, {}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if method != "GET":
            self.writes += 1
        request = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310  (cluster-internal http)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise ApiError(f"{method} {path}: HTTP {error.code} {error.read()[:300].decode(errors='replace')}") from error
        except (urllib.error.URLError, TimeoutError) as error:
            raise ApiError(f"{method} {path}: {error}") from error
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode(errors="replace")

    def get(self, path: str) -> Json:
        return self.call("GET", path)


def wait_ready(client: Client, path: str, seconds: int = 120) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            client.call("GET", path)
            return
        except ApiError as error:
            if time.monotonic() > deadline:
                raise ApiError(f"not ready after {seconds}s: {error}") from error
            time.sleep(3)


# --- generic object handling of the Servarr APIs (fields = [{name, value}]) ------------------------------------------------


def field_values(item: dict[str, Any]) -> dict[str, Any]:
    return {f["name"]: f.get("value") for f in item.get("fields", [])}


def set_fields(item: dict[str, Any], desired: dict[str, Any]) -> bool:
    """Set `desired` on item['fields']; return True when something changed. Masked secrets are not comparable and are skipped."""
    changed = False
    for field in item.get("fields", []):
        name = field["name"]
        if name not in desired:
            continue
        if field.get("value") == MASK and not os.environ.get("ARR_BOOTSTRAP_FORCE"):
            continue
        if field.get("value") != desired[name]:
            field["value"] = desired[name]
            changed = True
    unknown = set(desired) - {f["name"] for f in item.get("fields", [])}
    if unknown:
        raise ApiError(f"{item.get('name')}: the app has no field(s) {sorted(unknown)} (schema changed after an upgrade?)")
    return changed


def ensure_object(
    client: Client,
    path: str,
    name: str,
    implementation: str,
    fields: dict[str, Any],
    top: dict[str, Any] | None = None,
    query: str = "",
) -> str:
    """Create `name` from the app's own schema (so every required default is present) or update it when it differs."""
    top = top or {}
    existing = {item["name"]: item for item in client.get(path)}
    if name in existing:
        item = existing[name]
        changed = set_fields(item, fields)
        for key, value in top.items():
            if item.get(key) != value:
                item[key] = value
                changed = True
        if not changed:
            return "ok"
        client.call("PUT", f"{path}/{item['id']}", item, query=query)
        return "updated"
    schema = next((s for s in client.get(f"{path}/schema") if s["implementation"] == implementation), None)
    if schema is None:
        raise ApiError(f"{path}: the app has no implementation {implementation}")
    schema.pop("presets", None)
    schema["name"] = name
    schema.update(top)
    set_fields(schema, fields)
    client.call("POST", path, schema, query=query)
    return "created"


def log(message: str) -> None:
    print(message, flush=True)


# --- targets ------------------------------------------------------------------------------------------------------------


def qbittorrent(cfg: dict[str, Any]) -> Client:
    client = Client(cfg["url"])
    wait_ready(client, "/api/v2/app/version")
    # Not logged in on purpose: the pod accepts the cluster pod network without a password (WebUI\AuthSubnetWhitelist),
    # and its NetworkPolicy admits only the authentik proxy and the arr apps.
    current = client.get("/api/v2/app/preferences")
    wanted = {k: v for k, v in cfg["preferences"].items() if current.get(k) != v}
    if wanted:
        client.call("POST", "/api/v2/app/setPreferences", form={"json": json.dumps(wanted)})
        log(f"qbittorrent: preferences updated: {sorted(wanted)}")
    categories = client.get("/api/v2/torrents/categories")
    for name, path in cfg["categories"].items():
        if name not in categories:
            client.call("POST", "/api/v2/torrents/createCategory", form={"category": name, "savePath": path})
            log(f"qbittorrent: category {name} created")
        elif categories[name].get("savePath") != path:
            client.call("POST", "/api/v2/torrents/editCategory", form={"category": name, "savePath": path})
            log(f"qbittorrent: category {name} -> {path}")
    return client


def servarr(name: str, cfg: dict[str, Any], key: str) -> Client:
    client = Client(cfg["url"], key, "/api/v3")
    wait_ready(client, "/system/status")
    roots = {r["path"].rstrip("/") for r in client.get("/rootfolder")}
    for path in cfg["rootFolders"]:
        if path.rstrip("/") not in roots:
            client.call("POST", "/rootfolder", {"path": path})
            log(f"{name}: root folder {path} created")
    media = client.get("/config/mediamanagement")
    changed = {k: v for k, v in cfg["mediaManagement"].items() if media.get(k) != v}
    if changed:
        client.call("PUT", f"/config/mediamanagement/{media['id']}", {**media, **changed})
        log(f"{name}: media management {changed}")
    handling = client.get("/config/downloadclient")
    changed = {k: v for k, v in cfg["completedDownloadHandling"].items() if handling.get(k) != v}
    if changed:
        client.call("PUT", f"/config/downloadclient/{handling['id']}", {**handling, **changed})
        log(f"{name}: download handling {changed}")
    dc = cfg["downloadClient"]
    fields = {"host": dc["host"], "port": dc["port"], "useSsl": False, dc["categoryField"]: dc["category"], "initialState": 0}
    top = {"enable": True, "protocol": "torrent", "priority": 1, "removeCompletedDownloads": dc["removeCompleted"], "removeFailedDownloads": True}
    result = ensure_object(client, "/downloadclient", dc["name"], "QBittorrent", fields, top)
    if result != "ok":
        log(f"{name}: download client {dc['name']} {result}")
    return client


def prowlarr(cfg: dict[str, Any], keys: dict[str, str]) -> Client:
    client = Client(cfg["url"], keys["prowlarr"], "/api/v1")
    wait_ready(client, "/system/status")
    tags = {t["label"]: t["id"] for t in client.get("/tag")}
    if cfg["flaresolverr"]["tag"] not in tags:
        tags[cfg["flaresolverr"]["tag"]] = client.call("POST", "/tag", {"label": cfg["flaresolverr"]["tag"]})["id"]
        log(f"prowlarr: tag {cfg['flaresolverr']['tag']} created")
    fs_tag = tags[cfg["flaresolverr"]["tag"]]
    result = ensure_object(
        client, "/indexerproxy", "FlareSolverr", "FlareSolverr",
        {"host": cfg["flaresolverr"]["url"], "requestTimeout": cfg["flaresolverr"]["timeout"]}, {"tags": [fs_tag]},
    )  # fmt: skip
    if result != "ok":
        log(f"prowlarr: FlareSolverr proxy {result}")
    for app in cfg["applications"]:
        fields = {"prowlarrUrl": cfg["selfUrl"], "baseUrl": app["url"], "apiKey": keys[app["name"].lower()]}
        result = ensure_object(client, "/applications", app["name"], app["name"], fields, {"syncLevel": "fullSync", "enable": True})
        if result != "ok":
            log(f"prowlarr: application {app['name']} {result}")
    profile = client.get("/appprofile")[0]["id"]
    for indexer in cfg["indexers"]:
        top = {"enable": True, "appProfileId": profile, "tags": [fs_tag] if indexer.get("flaresolverr") else []}
        existing = {i["definitionName"]: i for i in client.get("/indexer")}
        if indexer["definition"] in existing:
            continue  # created once; the owner may tune it in the UI (priority, limits) without this job reverting it
        schema = next((s for s in client.get("/indexer/schema") if s.get("definitionName") == indexer["definition"]), None)
        if schema is None:
            raise ApiError(f"prowlarr: unknown indexer definition {indexer['definition']}")
        schema.pop("presets", None)
        schema.update(top)
        try:
            client.call("POST", "/indexer", schema, query="?forceSave=true")
        except ApiError as error:
            # A public indexer is often down or blocked; that must not fail the job (and page anyone). It is retried next run.
            log(f"WARN prowlarr: indexer {indexer['definition']} not created: {str(error)[:200]}")
            continue
        log(f"prowlarr: indexer {indexer['definition']} created")
    return client


def run(cfg: dict[str, Any], keys: dict[str, str]) -> int:
    failures = 0
    steps = [("qbittorrent", lambda: qbittorrent(cfg["qbittorrent"]))]
    steps += [(n, lambda n=n: servarr(n, cfg[n], keys[n])) for n in ("sonarr", "radarr")]
    steps += [("prowlarr", lambda: prowlarr(cfg["prowlarr"], keys))]
    for name, step in steps:
        try:
            client = step()
            log(f"{name}: converged ({client.writes} write calls)")
        except (ApiError, KeyError) as error:
            failures += 1
            print(f"ERROR {name}: {error}", file=sys.stderr, flush=True)
    return 1 if failures else 0


def main() -> int:
    with open(os.environ.get("BOOTSTRAP_CONFIG", "/config/bootstrap.json")) as handle:
        cfg = json.load(handle)
    keys = {n: os.environ[f"{n.upper()}_API_KEY"] for n in ("sonarr", "radarr", "prowlarr")}
    return run(cfg, keys)


if __name__ == "__main__":
    sys.exit(main())
