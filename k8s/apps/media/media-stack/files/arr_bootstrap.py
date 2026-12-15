#!/usr/bin/env python3
"""Idempotent wiring of the media stack, run by the `arr-bootstrap` CronJob (stdlib only, no state, safe to run any time).

Declarative: it reads /config/bootstrap.json (rendered from `bootstrap` in values.yaml) and makes the live apps match it:

  qBittorrent  preferences (save paths, automatic torrent management, seeding limits) and the categories tv/movies
  Sonarr/Radarr  root folders, Media Management (copyUsingHardlinks), the qBittorrent download client with its category
  Prowlarr     the FlareSolverr proxy (tag), the Sonarr/Radarr applications, the public indexers and the private ones whose
               credentials are present in the environment (p2pbg)
  Bazarr       Sonarr/Radarr connection, subtitle languages + the default language profile (so EVERY new series/movie gets
               subtitles in English and Bulgarian), subtitle providers
  Jellyfin     (needs the admin account in the `jellyfin-admin` secret) first-start wizard, Movies/Shows libraries, NVENC, the
               audio/subtitle language defaults of users that have none
  Seerr        sign-in with that Jellyfin admin (= Seerr's setup), enabled libraries, Radarr/Sonarr with the Configarr profiles
  Maintainerr  Jellyfin (API key), Radarr, Sonarr, Seerr (API key), qBittorrent and four clean-up rule groups (created once, the owner tunes them)
  Cleanuparr   the admin account (password derived from the Prowlarr API key, never typed), no login from the pod network, Sonarr/Radarr,
               the qBittorrent client, the queue cleaner (stuck metadata, stalled and errored torrents are removed, blocklisted, searched again)

An object is only written when it differs, so a converged run changes nothing. Secrets are never printed; the apps mask them
when they are read back, so a masked field is not compared (set ARR_BOOTSTRAP_FORCE=1 to rewrite after rotating an API key).
A public indexer that cannot be created (site down/blocked) is only a warning. Exit code 1 if any target failed, so the Job (and the alert on it) shows it; the other targets are still processed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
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

    def __init__(self, base: str, api_key: str = "", prefix: str = "", header: str = "X-Api-Key") -> None:
        self.base, self.api_key, self.prefix, self.header = base.rstrip("/"), api_key, prefix, header
        self.writes = 0
        self.restart_pending = False  # Jellyfin: a setting that only takes effect at start-up was changed (see restart_jellyfin)
        self.cookie = ""
        self.last_headers: Any = {}

    def call(self, method: str, path: str, body: Json = None, form: dict[str, str] | list[tuple[str, str]] | None = None, query: str = "", raw: tuple[bytes, str] | None = None) -> Json:
        """`raw` = (payload, content type) for non-JSON bodies such as an image."""
        url = f"{self.base}{self.prefix}{path}{query}"
        data, headers = None, {}
        if self.api_key:
            headers[self.header] = self.api_key
        if self.cookie:
            headers["Cookie"] = self.cookie
        if raw is not None:
            data, headers["Content-Type"] = raw
        elif form is not None:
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
                self.last_headers = response.headers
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

    def login(self, path: str, body: Json) -> Json:
        """Sign in (POST) and keep the session cookie. Not a configuration change, so it is not counted as a write."""
        result = self.call("POST", path, body)
        self.writes -= 1
        pairs = [c.split(";", 1)[0] for c in self.last_headers.get_all("Set-Cookie") or []]
        if pairs:
            self.cookie = "; ".join(pairs)
        return result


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
    if cfg.get("profile", {}).get("adoptFrom"):
        adopt_profile(client, name, cfg["profile"]["name"], cfg["profile"]["adoptFrom"])
    return client


def adopt_profile(client: Client, name: str, wanted: str, stock: list[str]) -> None:
    """Move every series/movie that sits on a stock profile to the managed HD profile (Configarr: language + release scoring).

    Only the stock names in `stock` are touched, so a profile you made yourself keeps its items. Skipped until Configarr has created
    the profile (it runs every 6 h; the next 10-minute run picks it up). One bulk call, nothing when converged.
    """
    ids = {p["name"]: p["id"] for p in client.get("/qualityprofile")}
    if wanted not in ids:
        log(f"{name}: profile {wanted} does not exist yet (Configarr has not run): items stay where they are")
        return
    kind, field = ("series", "seriesIds") if name == "sonarr" else ("movie", "movieIds")
    leave = {ids[n] for n in stock if n in ids and n != wanted}
    moving = [i["id"] for i in client.get(f"/{kind}") if i["qualityProfileId"] in leave]
    if moving:
        client.call("PUT", f"/{kind}/editor", {field: moving, "qualityProfileId": ids[wanted]})
        log(f"{name}: {len(moving)} {kind} moved to the {wanted} profile")


SEEDERS_FIELD = "torrentBaseSettings.appMinimumSeeders"  # per indexer: what Sonarr/Radarr require (unset = the Prowlarr sync profile's 1); usenet has none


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
    for definition in cfg.get("disable", []):  # a stock definition replaced by one of ours: switched off, not deleted
        for item in client.get("/indexer"):
            if item["definitionName"] == definition and item["enable"]:
                client.call("PUT", f"/indexer/{item['id']}", {**item, "enable": False}, query="?forceSave=true")
                log(f"prowlarr: indexer {definition} disabled (replaced)")
    existing = {i["definitionName"]: i for i in client.get("/indexer")}  # one read for the whole loop (70+ indexers)
    schemas: list[dict[str, Any]] = []  # the definition catalogue is several MB: fetched at most once, and only when something is new
    batch, attempted, deferred = cfg.get("newIndexersPerRun", 15), 0, 0  # every new indexer costs Prowlarr seconds (it also syncs it to Sonarr/Radarr): a Job deadline must survive 70 of them
    for indexer in cfg["indexers"]:
        creds = {field: os.environ.get(var, "") for field, var in indexer.get("credentials", {}).items()}
        if indexer.get("credentials") and not all(creds.values()):
            log(f"prowlarr: indexer {indexer['definition']} skipped: credentials not set (seal them with scripts/media-credentials.py)")
            continue
        top = {"enable": True, "appProfileId": profile, "tags": [fs_tag] if indexer.get("flaresolverr") else []}
        if "priority" in indexer:
            top["priority"] = indexer["priority"]
        fields = {**creds, **indexer.get("fields", {})}
        seeders = indexer.get("minimumSeeders", cfg.get("minimumSeeders"))
        if indexer["definition"] in existing:
            item = existing[indexer["definition"]]
            changes: list[str] = []
            if indexer.get("flaresolverr") and fs_tag not in item.get("tags", []):  # only ever ADDED: the owner's other tuning (priority, limits) is never reverted
                item["tags"] = [*item.get("tags", []), fs_tag]
                changes.append("now goes through FlareSolverr")
            seeders_field = next((f for f in item.get("fields", []) if f["name"] == SEEDERS_FIELD), None)
            if seeders is not None and seeders_field is not None and seeders_field.get("value") is None:  # filled in only while unset: a value the owner chose in the UI stays
                if attempted < batch:  # a write is synced to Sonarr and Radarr: the same per-run budget as a new indexer
                    attempted += 1
                    seeders_field["value"] = seeders
                    changes.append(f"minimum seeders {seeders}")
                else:
                    deferred += 1
            if changes:
                client.call("PUT", f"/indexer/{item['id']}", item, query="?forceSave=true")
                log(f"prowlarr: indexer {indexer['definition']} {', '.join(changes)}")
            if not fields:
                continue  # created once; the owner may tune it in the UI (priority, limits) without this job reverting it
            if set_fields(item, fields):  # credentials/fields we manage; masked passwords are compared only with FORCE
                client.call("PUT", f"/indexer/{item['id']}", item, query="?forceSave=true")
                log(f"prowlarr: indexer {indexer['definition']} updated")
            continue
        if attempted >= batch:
            deferred += 1
            continue
        attempted += 1
        schemas = schemas or client.get("/indexer/schema")
        schema = next((s for s in schemas if s.get("definitionName") == indexer["definition"]), None)
        if schema is None:
            raise ApiError(f"prowlarr: unknown indexer definition {indexer['definition']}")
        schema.pop("presets", None)
        schema.update(top)
        set_fields(schema, fields)
        if seeders is not None:
            for field in schema.get("fields", []):
                if field["name"] == SEEDERS_FIELD:
                    field["value"] = seeders
        try:
            existing[indexer["definition"]] = client.call("POST", "/indexer", schema, query="?forceSave=true") or schema
        except ApiError as error:
            # A public indexer is often down or blocked; that must not fail the job (and page anyone). It is retried next run.
            log(f"WARN prowlarr: indexer {indexer['definition']} not created: {str(error)[:200]}")
            continue
        log(f"prowlarr: indexer {indexer['definition']} created")
    if deferred:
        log(f"prowlarr: {deferred} more indexers follow in the next runs (at most {batch} new or changed ones per run)")
    return client


def form_pairs(prefix: str, values: dict[str, Any], current: dict[str, Any]) -> list[tuple[str, str]]:
    """Bazarr settings are posted as `settings-<section>-<key>` form fields (lists repeat the field); only differences."""
    pairs: list[tuple[str, str]] = []
    for key, wanted in values.items():
        if current.get(key) == wanted:
            continue
        for item in wanted if isinstance(wanted, list) else [wanted]:
            pairs.append((f"{prefix}-{key}", str(item).lower() if isinstance(item, bool) else str(item)))
    return pairs


# The per-language flags of a Bazarr language profile item (all strings). A new Bazarr version may add one: add it here, existing profiles get rewritten.
BAZARR_ITEM_FLAGS = {"hi": "False", "forced": "False", "audio_exclude": "False", "audio_only_include": "False"}


def bazarr(cfg: dict[str, Any], keys: dict[str, str]) -> Client:
    client = Client(cfg["url"], keys["bazarr"], "/api", header="X-API-KEY")
    wait_ready(client, "/system/ping")
    current = client.get("/system/settings")
    providers = list(cfg["providers"])
    sections: dict[str, dict[str, Any]] = {
        "general": {
            **cfg["general"],
            "use_sonarr": True,
            "use_radarr": True,
            "serie_default_enabled": True,
            "serie_default_profile": cfg["profileId"],
            "movie_default_enabled": True,
            "movie_default_profile": cfg["profileId"],
        },
        "sonarr": {"ip": cfg["sonarr"]["host"], "port": cfg["sonarr"]["port"], "apikey": keys["sonarr"], "base_url": "", "ssl": False},
        "radarr": {"ip": cfg["radarr"]["host"], "port": cfg["radarr"]["port"], "apikey": keys["radarr"], "base_url": "", "ssl": False},
    }
    if "subf2m" in providers:  # subf2m refuses to work (ConfigurationError, throttled for 12 h) without a browser User-Agent
        sections["subf2m"] = {"user_agent": cfg["subf2mUserAgent"]}
    user, password = os.environ.get("OPENSUBTITLES_USERNAME", ""), os.environ.get("OPENSUBTITLES_PASSWORD", "")
    if user and password:
        providers.append("opensubtitlescom")
        sections["opensubtitlescom"] = {"username": user, "password": password, "use_hash": True}
    else:
        log("bazarr: opensubtitles.com not enabled: credentials not set (optional, see scripts/media-credentials.py)")
    sections["general"]["enabled_providers"] = providers
    pairs: list[tuple[str, str]] = []
    for section, values in sections.items():
        pairs += form_pairs(f"settings-{section}", values, current.get(section, {}))
    wanted_languages = list(cfg["languages"])
    enabled = [lang["code2"] for lang in client.get("/system/languages") if lang["enabled"]]
    if sorted(enabled) != sorted(wanted_languages):
        pairs += [("languages-enabled", code) for code in wanted_languages]
    profile = {
        "profileId": cfg["profileId"], "name": cfg["profileName"], "cutoff": None, "mustContain": [], "mustNotContain": [],
        "originalFormat": False, "tag": None,
        "items": [{"id": i + 1, "language": code, **BAZARR_ITEM_FLAGS} for i, code in enumerate(wanted_languages)],
    }  # fmt: skip
    have = client.get("/system/languages/profiles")
    # Every flag must be present: Bazarr only fills missing ones in at startup, and its indexer then dies with KeyError on the next
    # one it needs (`audio_only_include` since 1.6), so no subtitle is ever searched. A profile written before this was complete is rewritten.
    same = len(have) == 1 and have[0]["profileId"] == cfg["profileId"] and have[0]["name"] == cfg["profileName"] and [
        i["language"] for i in have[0]["items"]
    ] == wanted_languages and all(set(BAZARR_ITEM_FLAGS) <= set(i) for i in have[0]["items"])
    if not same:
        pairs.append(("languages-profiles", json.dumps([profile])))
    if pairs:
        client.call("POST", "/system/settings", form=pairs)
        log(f"bazarr: updated {sorted({k for k, _ in pairs})}")
    return client


NOT_CONFIGURED, JELLYFIN = 4, 2  # Seerr media server types
JF_AUTH = 'MediaBrowser Client="arr-bootstrap", Device="k8s", DeviceId="arr-bootstrap", Version="1"'


def same(have: Any, want: Any) -> bool:
    return sorted(have) == sorted(want) if isinstance(want, list) and isinstance(have, list) else have == want


def live_tv(client: Client, cfg: dict[str, Any], token: str) -> None:
    """IPTV: one M3U tuner and one XMLTV guide, both with the gateway's access token. Skipped (logged) without a token.

    The tuner is matched by its name and the guide by its URL without the query string, so a rotated token updates them in
    place (same Id) instead of piling up duplicates. Everything else the owner changes in the UI (channel mappings, categories) stays.
    """
    if not token:
        log("jellyfin: live tv skipped: no IPTV token (seal it with scripts/media-credentials.py --secret iptv-token)")
        return
    query = "?" + urllib.parse.urlencode({"token": token})
    tuner_want = {**cfg["tuner"]["options"], "Type": "m3u", "FriendlyName": cfg["tuner"]["name"], "Url": cfg["tuner"]["url"] + query}
    configured = client.get("/System/Configuration/livetv")
    tuner = next((t for t in configured["TunerHosts"] if t.get("FriendlyName") == tuner_want["FriendlyName"]), None)
    if tuner is None or any(not same(tuner.get(k), v) for k, v in tuner_want.items()):
        client.call("POST", "/LiveTv/TunerHosts", {**(tuner or {}), **tuner_want})
        log(f"jellyfin: live tv tuner {tuner_want['FriendlyName']} {'updated' if tuner else 'added'}")
    guide_url = cfg["guide"]["url"]
    guide_want = {"Type": "xmltv", "Path": guide_url + query, "EnableAllTuners": True}
    guide = next((g for g in configured["ListingProviders"] if g.get("Type") == "xmltv" and str(g.get("Path", "")).split("?")[0] == guide_url), None)
    if guide is None or any(not same(guide.get(k), v) for k, v in guide_want.items()):
        client.call("POST", "/LiveTv/ListingProviders", {**(guide or {}), **guide_want})
        log(f"jellyfin: live tv guide {'updated' if guide else 'added'}")


def live_tv_recording(client: Client, cfg: dict[str, Any]) -> None:
    """Where recordings go (a writable folder on the media volume) and the padding around a programme."""
    desired = {"RecordingPath": cfg["path"], "EnableRecordingSubfolders": cfg["subfolders"], "PrePaddingSeconds": cfg["prePaddingSeconds"], "PostPaddingSeconds": cfg["postPaddingSeconds"]}
    current = client.get("/System/Configuration/livetv")
    drift = {k: v for k, v in desired.items() if not same(current.get(k), v)}
    if drift:
        client.call("POST", "/System/Configuration/livetv", {**current, **drift})
        log(f"jellyfin: live tv recording set {sorted(drift)}")


def home_tiles(client: Client, session: dict[str, Any], tiles: dict[str, str], directory: str) -> None:
    """Custom pictures for the home-screen tiles (Movies, Shows, Live TV, Recordings): uploaded when missing or when the file changed.

    A tile only exists once its view does (Live TV needs a tuner, Recordings a recording path): until then it is skipped and the next
    run (10 min) picks it up. Jellyfin stores the upload byte for byte, so its `Size` tells whether ours is already there.
    """
    views = {v["Name"]: v["Id"] for v in client.get(f"/UserViews?userId={session['User']['Id']}")["Items"]}
    for name, filename in tiles.items():
        if name not in views:
            continue
        with open(os.path.join(directory, filename), "rb") as handle:
            picture = handle.read()
        have = next((i.get("Size") for i in client.get(f"/Items/{views[name]}/Images") if i["ImageType"] == "Primary"), None)
        if have == len(picture):
            continue
        content_type = "image/png" if picture[:4] == b"\x89PNG" else "image/jpeg"
        client.call("POST", f"/Items/{views[name]}/Images/Primary", raw=(base64.b64encode(picture), content_type))
        log(f"jellyfin: tile picture set for {name}")


def branding(client: Client, directory: str) -> None:
    """The Jellyfin look: custom CSS (Dashboard > General > Branding) with the wordmark inlined as a data URI.

    files/branding/jellyfin.css holds `__LOGO__` where the picture goes (files/branding/logo.png), so the whole theme is one
    self-contained string and no extra file has to be served. The stored CSS is compared as-is: converged = no write.
    """
    with open(os.path.join(directory, "jellyfin.css")) as handle:
        css = handle.read()
    with open(os.path.join(directory, "logo.png"), "rb") as handle:
        logo = "data:image/png;base64," + base64.b64encode(handle.read()).decode()
    css = css.replace("__LOGO__", logo)
    current = client.get("/System/Configuration/branding")
    if current.get("CustomCss") != css:
        client.call("POST", "/System/Configuration/branding", {**current, "CustomCss": css})
        log("jellyfin: branding css set")


def jellyfin(cfg: dict[str, Any], creds: tuple[str, str], iptv_token: str = "") -> Client | None:
    """First-start wizard, libraries, NVENC, language defaults, Live TV. None = skipped (no admin credentials sealed yet)."""
    user, password = creds
    if not (user and password):
        log("jellyfin: skipped: no admin account (seal it with scripts/media-credentials.py --secret jellyfin-admin, or finish the wizard in the browser)")
        return None
    client = Client(cfg["url"], JF_AUTH, "", header="Authorization")
    wait_ready(client, "/System/Info/Public")
    meta = {"UICulture": "en-US", "MetadataCountryCode": cfg["metadata"]["country"], "PreferredMetadataLanguage": cfg["metadata"]["language"]}
    if not client.get("/System/Info/Public").get("StartupWizardCompleted"):
        client.call("POST", "/Startup/Configuration", {"ServerName": cfg["serverName"], **meta})
        client.get("/Startup/User")  # the wizard creates its first user lazily on this read
        client.call("POST", "/Startup/User", {"Name": user, "Password": password})
        client.call("POST", "/Startup/RemoteAccess", {"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False})
        client.call("POST", "/Startup/Complete")
        log("jellyfin: setup wizard completed")
    session = client.login("/Users/AuthenticateByName", {"Username": user, "Pw": password})
    client.api_key = f'{JF_AUTH}, Token="{session["AccessToken"]}"'
    folders = {f["Name"]: f for f in client.get("/Library/VirtualFolders")}
    for lib in cfg["libraries"]:
        if lib["name"] in folders:
            if lib["path"] not in folders[lib["name"]].get("Locations", []):
                log(f"WARN jellyfin: library {lib['name']} does not point at {lib['path']} (left alone: change it in Jellyfin)")
            continue
        options = {
            "PathInfos": [{"Path": lib["path"]}],
            "EnableRealtimeMonitor": True,
            "SaveLocalMetadata": False,  # /data is mounted read-only
            "PreferredMetadataLanguage": cfg["metadata"]["language"],
            "MetadataCountryCode": cfg["metadata"]["country"],
        }
        query = "?" + urllib.parse.urlencode({"name": lib["name"], "collectionType": lib["type"], "refreshLibrary": "true"})
        client.call("POST", "/Library/VirtualFolders", {"LibraryOptions": options}, query=query)
        log(f"jellyfin: library {lib['name']} created")
    encoding = client.get("/System/Configuration/encoding")
    drift = {k: v for k, v in cfg["encoding"].items() if not same(encoding.get(k), v)}
    if drift:
        client.call("POST", "/System/Configuration/encoding", {**encoding, **drift})
        log(f"jellyfin: encoding updated {sorted(drift)}")
    wanted = cfg.get("server", {})  # server-wide settings we manage (real-time monitor delay, ...); the rest of the document is kept
    if wanted:
        server = client.get("/System/Configuration")
        drift = {k: v for k, v in wanted.items() if not same(server.get(k), v)}
        if drift:
            client.call("POST", "/System/Configuration", {**server, **drift})
            log(f"jellyfin: server settings updated {sorted(drift)}")
            client.restart_pending = "EnableMetrics" in drift  # /metrics is mapped when the server starts
    defaults = cfg["userDefaults"]
    for person in client.get("/Users"):
        conf = person["Configuration"]
        if conf.get("AudioLanguagePreference") or conf.get("SubtitleLanguagePreference") or conf.get("SubtitleMode", "Default") != "Default":
            continue  # the user chose something: never overwrite it
        client.call("POST", "/Users/Configuration", {**conf, **defaults}, query=f"?userId={person['Id']}")
        log(f"jellyfin: language defaults set for {person['Name']}")
    jellyfin_restrict(client, cfg.get("restrictedUsers", {}))
    landing = cfg.get("landing", {})  # the web client's "default screen" per library, kept in each user's display preferences
    for person in client.get("/Users") if landing else []:
        query = f"?userId={person['Id']}&client=emby"
        prefs = client.get(f"/DisplayPreferences/usersettings{query}")
        custom = prefs.get("CustomPrefs") or {}
        missing = {k: v for k, v in landing.items() if not custom.get(k)}  # a screen the user chose is never overwritten
        if missing:
            client.call("POST", "/DisplayPreferences/usersettings", {**prefs, "CustomPrefs": {**custom, **missing}}, query=query)
            log(f"jellyfin: default screen {sorted(missing)} set for {person['Name']}")
    if "liveTv" in cfg:
        live_tv(client, cfg["liveTv"], iptv_token)
        if "recording" in cfg["liveTv"]:
            live_tv_recording(client, cfg["liveTv"]["recording"])
    if cfg.get("tiles"):
        home_tiles(client, session, cfg["tiles"], cfg.get("tilesDir", "/tiles"))
    if cfg.get("branding"):
        branding(client, cfg.get("brandingDir", "/branding"))
    return client


# Items without a rating are hidden from a restricted user too (Jellyfin's UnratedItem values): nothing slips through unrated.
JF_UNRATED = ["Movie", "Trailer", "Series", "Music", "Book", "LiveTvChannel", "LiveTvProgram", "ChannelContent", "Other"]


def jellyfin_restrict(client: Client, restricted: dict[str, dict[str, Any]]) -> None:
    """Parental controls of the named users: nothing above the age rating, no unrated items, no Live TV, no deleting. Only these policy
    fields are written; a user that is no administrator and does not exist yet is skipped (a later run applies it)."""
    people = {p["Name"].lower(): p for p in client.get("/Users")} if restricted else {}
    for name, rule in restricted.items():
        person = people.get(name.lower())
        if person is None:
            log(f"jellyfin: parental controls: user {name!r} does not exist yet (create it in Jellyfin, the next run applies them)")
            continue
        policy = person["Policy"]
        if policy.get("IsAdministrator"):
            raise ApiError(f"jellyfin: {name!r} is an administrator: parental controls would not hold, refusing to apply them")
        wanted = {
            "MaxParentalRating": rule["maxParentalRating"], "BlockUnratedItems": JF_UNRATED,
            "EnableLiveTvAccess": False, "EnableLiveTvManagement": False, "EnableContentDeletion": False, "EnableContentDownloading": False,
        }  # fmt: skip
        drift = {k: v for k, v in wanted.items() if not same(policy.get(k), v)}
        if drift:
            client.call("POST", f"/Users/{person['Id']}/Policy", {**policy, **drift})
            log(f"jellyfin: parental controls set for {person['Name']} ({sorted(drift)})")


def restart_jellyfin(client: Client) -> None:
    """Restart Jellyfin once, after everything else of this run is done, when a setting that only a restart applies was changed (/metrics)."""
    if client.restart_pending:
        client.restart_pending = False
        client.call("POST", "/System/Restart")
        log("jellyfin: restarting once to publish /metrics (EnableMetrics was switched on)")


JF_KEY_APP = "arr-bootstrap"


def jellyfin_api_key(client: Client) -> str:
    """The Jellyfin API key Sonarr/Radarr use to tell Jellyfin about changes (created once, found again by its app name)."""

    def find() -> str:
        return next((k["AccessToken"] for k in client.get("/Auth/Keys")["Items"] if k["AppName"] == JF_KEY_APP), "")

    key = find()
    if not key:
        client.call("POST", "/Auth/Keys", query="?" + urllib.parse.urlencode({"app": JF_KEY_APP}))
        key = find()
        log(f"jellyfin: API key {JF_KEY_APP} created")
    return key


def jellyfin_notify(cfg: dict[str, Any], keys: dict[str, str], jelly: Client | None) -> Client | None:
    """Sonarr and Radarr tell Jellyfin to rescan the moment they import, upgrade, rename or delete something.

    Jellyfin's own real-time monitor (inotify) stays on as the fallback, but it misses changes made while Jellyfin was down and
    batches slowly; this notification is the dependable path. None = skipped (Jellyfin not set up yet).
    """
    if jelly is None:
        return None
    key = jellyfin_api_key(jelly)
    last: Client | None = None
    for app, events in cfg["jellyfin"]["libraryUpdate"].items():
        client = Client(cfg[app]["url"], keys[app], "/api/v3")
        fields = {"host": cfg["jellyfin"]["host"], "port": cfg["jellyfin"]["port"], "useSsl": False, "apiKey": key, "updateLibrary": True, "notify": False}
        result = ensure_object(client, "/notification", "Jellyfin", "MediaBrowser", fields, {event: True for event in events})
        if result != "ok":
            log(f"{app}: Jellyfin library update {result}")
        last = client
    return last


SEERR_TAG_JOB = "process-blocklisted-tags"


def seerr_adult_filter(client: Client, cfg: dict[str, Any]) -> None:
    """Blocklisted tags (TMDB keywords, found by name) + the job that turns them into blocklist entries. The job also runs once whenever the
    keyword set changes (saving the setting does not start it). The name is percent-encoded (%20, not +): Seerr answers 400 to a +. A name TMDB does not know is skipped with a warning; a failed lookup raises
    (nothing is written), so a TMDB outage never shrinks the list: removed keywords are un-blocklisted by the next job run."""
    ids: set[int] = set()
    for name in cfg["keywords"]:
        found = client.get(f"/search/keyword?{urllib.parse.urlencode({'query': name, 'page': 1}, quote_via=urllib.parse.quote)}")
        match = next((k["id"] for k in found.get("results", []) if k["name"].lower() == name.lower()), None)
        if match is None:
            log(f"WARN seerr: adult filter: TMDB has no keyword named {name!r}, skipped")
        else:
            ids.add(match)
    if not ids:
        raise ApiError("seerr: adult filter: none of the keywords was found at TMDB, nothing written")
    wanted = {"blocklistedTags": ",".join(str(i) for i in sorted(ids)), "blocklistedTagsLimit": cfg["pages"], "hideBlocklisted": True}
    have = client.get("/settings/main")
    drift = {k: v for k, v in wanted.items() if not same(have.get(k), v)}
    if drift:
        client.call("POST", "/settings/main", drift)
        log(f"seerr: adult filter set ({len(ids)} keywords)")
    job = next((j for j in client.get("/settings/jobs") if j["id"] == SEERR_TAG_JOB), None)
    if job is None:
        raise ApiError(f"seerr: job {SEERR_TAG_JOB} not found")
    if job["cronSchedule"] != cfg["schedule"]:
        client.call("POST", f"/settings/jobs/{SEERR_TAG_JOB}/schedule", {"schedule": cfg["schedule"]})
        log(f"seerr: {SEERR_TAG_JOB} scheduled {cfg['schedule']}")
    if "blocklistedTags" in drift and not job["running"]:
        client.call("POST", f"/settings/jobs/{SEERR_TAG_JOB}/run")
        log("seerr: blocklisting the titles of the keywords now (the job takes a while)")


def seerr_age_gate(client: Client, cfg: dict[str, Any]) -> None:
    """Age gate for the child's Seerr: every PENDING request whose TMDB age rating (cfg["country"]) is not in cfg["allowed"] is declined, and
    the title is blocklisted so it disappears from Discover. A title without a rating in that country is declined too (fail closed).
    Titles inside the limit stay pending for the owner (or are approved when cfg["approveAllowed"]). A title whose details cannot be read is
    left pending with a warning: it is never approved by mistake. Runs with every arr-bootstrap run (10 min)."""
    country, allowed = cfg["country"], {a.upper() for a in cfg["allowed"]}
    pending = client.get("/request?filter=pending&take=100&sort=added")["results"]
    me = client.get("/auth/me")["id"] if pending else None
    for request in pending:
        kind, tmdb = request["type"], request["media"]["tmdbId"]
        try:
            if kind == "movie":
                details = client.get(f"/movie/{tmdb}")
                dates = [d for r in details.get("releases", {}).get("results", []) if r["iso_3166_1"] == country for d in r["release_dates"]]
                ratings = {d["certification"].strip().upper() for d in dates if d.get("certification", "").strip()}
                title = details.get("title", str(tmdb))
            else:
                details = client.get(f"/tv/{tmdb}")
                ratings = {r["rating"].strip().upper() for r in details.get("contentRatings", {}).get("results", []) if r["iso_3166_1"] == country and r.get("rating", "").strip()}
                title = details.get("name", str(tmdb))
        except ApiError as err:
            log(f"WARN seerr: age gate: request {request['id']} ({kind} {tmdb}) not checked, left pending: {err}")
            continue
        if ratings and ratings <= allowed:
            if cfg.get("approveAllowed"):
                client.call("POST", f"/request/{request['id']}/approve")
                log(f"seerr: age gate: approved {title!r} ({', '.join(sorted(ratings))})")
            continue
        client.call("POST", f"/request/{request['id']}/decline")
        client.call("POST", "/blocklist", {"tmdbId": tmdb, "mediaType": kind, "title": title, "user": me})
        log(f"seerr: age gate: declined and blocklisted {title!r} (rated {', '.join(sorted(ratings)) or 'nothing'} in {country}, allowed {sorted(allowed)})")


def seerr(cfg: dict[str, Any], creds: tuple[str, str], arr_keys: dict[str, str]) -> Client | None:
    """Sign in with the Jellyfin admin (the very first sign-in IS the setup), libraries, Sonarr/Radarr, finish the wizard."""
    user, password = creds
    if not (user and password):
        log("seerr: skipped: no Jellyfin admin account (seal it with scripts/media-credentials.py --secret jellyfin-admin)")
        return None
    client = Client(cfg["url"], "", "/api/v1")
    wait_ready(client, "/status")
    public = client.get("/settings/public")
    initialized = public["initialized"]
    login = {"username": user, "password": password}
    if public["mediaServerType"] == NOT_CONFIGURED:  # only the very first sign-in may name the server (Seerr refuses it afterwards)
        jf = cfg["jellyfin"]
        email = f"{user}@homelab.invalid"  # Seerr wants one for the first user; nothing is ever sent to it
        login.update({"hostname": jf["host"], "port": jf["port"], "useSsl": False, "urlBase": "", "email": email, "serverType": JELLYFIN})
    client.login("/auth/jellyfin", login)
    jf = cfg["jellyfin"]
    wanted = [lib["name"] for lib in jf["libraries"]]
    libraries = client.get("/settings/jellyfin/library")
    if sorted(lib["name"] for lib in libraries) != sorted(wanted):
        libraries = client.call("POST", "/settings/jellyfin/library/sync")
        log("seerr: Jellyfin libraries synced")
    for lib in libraries:
        if lib["name"] in wanted and not lib["enabled"]:
            client.call("PUT", f"/settings/jellyfin/library/{lib['id']}", {"enabled": True})
            log(f"seerr: library {lib['name']} enabled")
    for app in ("radarr", "sonarr"):
        conn = {"hostname": cfg[app]["host"], "port": cfg[app]["port"], "apiKey": arr_keys[app], "useSsl": False, "baseUrl": ""}
        probe = client.call("POST", f"/settings/{app}/test", conn)  # a read: lists profiles and root folders
        client.writes -= 1
        profile = next((p for p in probe["profiles"] if p["name"] == cfg[app]["profile"]), None)
        if profile is None:
            log(f"WARN seerr: {app} has no quality profile {cfg[app]['profile']!r} yet (run Configarr: kubectl -n media-stack create job --from=cronjob/configarr x); {app} not connected")
            continue
        desired = {
            "name": app.capitalize(), **conn, "activeProfileId": profile["id"], "activeProfileName": profile["name"],
            "activeDirectory": cfg[app]["rootFolder"], "is4k": False, "isDefault": True, "tags": [], "syncEnabled": True, "preventSearch": False,
            **cfg[app].get("extra", {}),
        }  # fmt: skip
        existing = next((e for e in client.get(f"/settings/{app}") if not e.get("is4k")), None)
        if existing is None:
            client.call("POST", f"/settings/{app}", desired)
            log(f"seerr: {app} connected")
        elif any(not same(existing.get(k), v) for k, v in desired.items()):
            client.call("PUT", f"/settings/{app}/{existing['id']}", {**existing, **desired})
            log(f"seerr: {app} updated")
    main = cfg.get("main")  # settings of Seerr itself that we pin (e.g. `defaultPermissions`: new users may only request); the rest is kept
    if main:
        have = client.get("/settings/main")
        drift = {k: v for k, v in main.items() if not same(have.get(k), v)}
        if drift:
            client.call("POST", "/settings/main", drift)
            log(f"seerr: settings {sorted(drift)} set")
    if "adultFilter" in cfg:
        seerr_adult_filter(client, cfg["adultFilter"])
    if "ageGate" in cfg and initialized:
        seerr_age_gate(client, cfg["ageGate"])
    if not initialized:
        client.call("POST", "/settings/initialize")
        log("seerr: setup wizard completed")
    return client


CLEANUPARR_USER = "admin"


def cleanuparr_password(prowlarr_key: str) -> str:
    """The Cleanuparr admin password: derived from a secret the cluster already has, so nobody has to type, seal or remember one. The
    UI is behind authentik and the pod network needs no login (below); this only serves the first run and a run from outside the trusted networks."""
    return hmac.new(prowlarr_key.encode(), b"cleanuparr-admin", hashlib.sha256).hexdigest()


def cleanuparr_put(client: Client, path: str, desired: dict[str, Any]) -> bool:
    """GET `path`, overlay `desired` (nested dicts merge), PUT back only when something differs. True when written."""
    current = client.get(path)

    def merge(have: dict[str, Any], want: dict[str, Any]) -> bool:
        changed = False
        for key, value in want.items():
            if isinstance(value, dict) and isinstance(have.get(key), dict):
                changed |= merge(have[key], value)
            elif have.get(key) != value:
                have[key] = value
                changed = True
        return changed

    if not merge(current, desired):
        return False
    client.call("PUT", path, current)
    return True


def cleanuparr_rule(client: Client, kind: str, rule: dict[str, Any]) -> str:
    """One queue rule (`stall` or `slow`), found by name; the dashboard keeps whatever else the owner adds."""
    existing = {r["name"]: r for r in client.get(f"/queue-rules/{kind}")}
    if rule["name"] not in existing:
        client.call("POST", f"/queue-rules/{kind}", rule)
        return "created"
    have = existing[rule["name"]]
    if all(have.get(k) == v for k, v in rule.items()):
        return "ok"
    client.call("PUT", f"/queue-rules/{kind}/{have['id']}", {**have, **rule})
    return "updated"


def cleanuparr_seeding_rule(client: Client, client_id: str, rule: dict[str, Any]) -> str:
    """One seeding rule of the Download Cleaner for a download client, found by name; other rules the owner adds are kept."""
    existing = {r["name"]: r for r in client.get(f"/seeding-rules/{client_id}")}
    if rule["name"] not in existing:
        client.call("POST", f"/seeding-rules/{client_id}", rule)
        return "created"
    have = existing[rule["name"]]
    if all(have.get(k) == v for k, v in rule.items()):
        return "ok"
    client.call("PUT", f"/seeding-rules/{have['id']}", {**have, **rule})  # the priority is not part of an update (it has its own endpoint)
    return "updated"


def cleanuparr(cfg: dict[str, Any], keys: dict[str, str]) -> Client:
    client = Client(cfg["url"], "", "/api")
    wait_ready(client, "/auth/status")
    status = client.get("/auth/status")
    password = cleanuparr_password(keys["prowlarr"])
    credentials = {"username": CLEANUPARR_USER, "password": password}
    if not status["setupCompleted"]:
        client.call("POST", "/auth/setup/account", credentials)
        client.call("POST", "/auth/setup/complete")
        log("cleanuparr: admin account created")
    if not status["authBypassActive"]:  # the very first run, before the pod network is trusted (or a run from elsewhere)
        tokens = client.call("POST", "/auth/login", credentials)
        client.writes -= 1  # signing in is not a configuration change
        client.header, client.api_key = "Authorization", f"Bearer {tokens['tokens']['accessToken']}"
    if cleanuparr_put(client, "/configuration/general", {"auth": {"disableAuthForLocalAddresses": True, "trustForwardedHeaders": False, "trustedNetworks": cfg["trustedNetworks"]}}):
        log("cleanuparr: no login from the pod network (authentik is the front door)")
    for app in ("sonarr", "radarr"):
        wanted = cfg[app]
        instances = {i["name"]: i for i in client.get(f"/configuration/{app}")["instances"]}
        body = {"enabled": True, "name": wanted["name"], "url": wanted["url"], "apiKey": keys[app], "version": wanted["version"]}
        if wanted["name"] not in instances:
            client.call("POST", f"/configuration/{app}/instances", body)
            log(f"cleanuparr: {app} connected")
            continue
        have = instances[wanted["name"]]  # the API key comes back masked: only rewritten when forced (rotated key)
        if os.environ.get("ARR_BOOTSTRAP_FORCE") or have["url"].rstrip("/") != wanted["url"].rstrip("/") or have["version"] != wanted["version"] or not have["enabled"]:
            client.call("PUT", f"/configuration/{app}/instances/{have['id']}", body)
            log(f"cleanuparr: {app} updated")
    download = cfg["downloadClient"]
    clients = {c["name"]: c for c in client.get("/configuration/download_client")["clients"]}
    body = {"enabled": True, "name": download["name"], "typeName": "qBittorrent", "host": download["host"]}
    if download["name"] not in clients:
        client.call("POST", "/configuration/download_client", body)
        log("cleanuparr: qBittorrent connected")
    elif clients[download["name"]]["host"].rstrip("/") != download["host"].rstrip("/") or not clients[download["name"]]["enabled"]:
        client.call("PUT", f"/configuration/download_client/{clients[download['name']]['id']}", {**clients[download["name"]], **body})
        log("cleanuparr: qBittorrent updated")
    cleaner = cfg["queueCleaner"]
    if cleanuparr_put(client, "/configuration/queue_cleaner", {
        "enabled": True,
        "cronExpression": cleaner["cronExpression"],
        "downloadingMetadataMaxStrikes": cleaner["downloadingMetadataMaxStrikes"],
        "errored": {"maxStrikes": cleaner["erroredMaxStrikes"]},
        # Exclude + no patterns = every blocked/failed import counts, whatever the arr's reason (Include would need a pattern list)
        "failedImport": {"maxStrikes": cleaner["failedImportMaxStrikes"], "ignorePrivate": True, "deletePrivate": False, "patternMode": "Exclude", "patterns": []},
    }):  # fmt: skip
        log("cleanuparr: queue cleaner set")
    stalled = {
        "name": cleaner["stalledRuleName"], "enabled": True, "maxStrikes": cleaner["stalledMaxStrikes"], "privacyType": "Public", "contentType": "All",
        "minCompletionPercentage": 0, "maxCompletionPercentage": 100, "resetStrikesOnProgress": True,
    }  # fmt: skip
    result = cleanuparr_rule(client, "stall", stalled)
    if result != "ok":
        log(f"cleanuparr: stall rule {result}")

    # Download Cleaner: a finished torrent is STOPPED (not deleted) once it has seeded enough; it stays in qBittorrent with its files.
    seeding = cfg["downloadCleaner"]
    if cleanuparr_put(client, "/configuration/download_cleaner", {"enabled": True, "cronExpression": seeding["cronExpression"], "useAdvancedScheduling": False}):
        log("cleanuparr: download cleaner set")
    (qbit,) = [c for c in client.get("/configuration/download_client")["clients"] if c["name"] == download["name"]]
    seed_rule = {
        "name": seeding["ruleName"], "categories": seeding["categories"], "privacyType": "Public", "maxRatio": seeding["maxRatio"],
        "minSeedTime": seeding["minSeedTimeHours"], "maxSeedTime": seeding["maxSeedTimeHours"], "deleteSourceFiles": seeding["deleteSourceFiles"],
        "action": seeding["action"],
    }  # fmt: skip
    result = cleanuparr_seeding_rule(client, qbit["id"], seed_rule)
    if result != "ok":
        log(f"cleanuparr: seeding rule {result}")
    blocker = cfg["malwareBlocker"]
    blocklist = {"enabled": True, "blocklistType": "Blacklist", "blocklistPath": blocker["blocklistUrl"]}
    if cleanuparr_put(client, "/configuration/malware_blocker", {
        "enabled": True, "cronExpression": blocker["cronExpression"], "useAdvancedScheduling": False, "ignorePrivate": blocker["ignorePrivate"],
        "deletePrivate": blocker["deletePrivate"], "processNoContentId": blocker["processNoContentId"], "deleteIfAnyFileBlocked": blocker["deleteIfAnyFileBlocked"],
        "sonarr": blocklist, "radarr": blocklist,
    }):  # fmt: skip
        log("cleanuparr: malware blocker set")
    sync = cfg["blacklistSync"]
    # the schedule of the sync is fixed (hourly)
    if cleanuparr_put(client, "/configuration/blacklist_sync", {"enabled": True, "blacklistPath": sync["blocklistUrl"]}):
        log("cleanuparr: blacklist sync set (qBittorrent excluded file names)")
    if cleanuparr_seeker(client, cfg["seeker"]):
        log("cleanuparr: seeker set (missing items are searched by itself)")
    return client


def cleanuparr_seeker(client: Client, seeker: dict[str, Any]) -> bool:
    """The Seeker: proactive search of what is still missing, so a replacement search that Cleanuparr skipped (a release that came back
    after its removal) needs no manual search. GET, overlay, PUT only on a difference. True when written."""
    current = client.get("/configuration/seeker")
    top = {"searchEnabled": True, "searchInterval": seeker["intervalMinutes"], "proactiveSearchEnabled": seeker["proactive"], "postReleaseGraceHours": seeker["postReleaseGraceHours"]}
    per_instance = {
        "enabled": seeker["proactive"], "monitoredOnly": True, "activeDownloadLimit": seeker["activeDownloadLimit"], "minCycleTimeDays": seeker["minCycleDays"],
        "ignoreStruckDownloads": seeker["ignoreStruckDownloads"], "restUnitsEnabled": seeker["restUnits"], "restMaxDays": seeker["restMaxDays"],
    }  # fmt: skip
    changed = False
    for target, wanted in [(current, top), *((i, per_instance) for i in current["instances"])]:
        for key, value in wanted.items():
            if target.get(key) != value:
                target[key] = value
                changed = True
    if changed:
        client.call("PUT", "/configuration/seeker", current)
    return changed


# Maintainerr: rule groups are created ONCE (found again by name; the owner tunes them in the UI afterwards, the job never reverts them).
# Jellyfin property ids of Maintainerr's rule engine (apps/server/src/modules/rules/constants): application 6 = Jellyfin.
MT_JELLYFIN = 6
MT_ADD_DATE, MT_VIEW_COUNT, MT_LAST_VIEWED, MT_SHOW_LAST_WATCHED, MT_SHOW_LAST_EPISODE_ADDED, MT_SHOW_VIEWS = 0, 5, 7, 13, 16, 17
MT_BEFORE, MT_EQUALS = 5, 2  # RulePossibility
MT_NUMBER = 0  # RuleType: a number; on a date property with BEFORE it means "this many seconds ago"


def maintainerr_rule(prop: int, action: int, value: int, operator: int | None) -> dict[str, Any]:
    return {"operator": operator, "action": action, "firstVal": [MT_JELLYFIN, prop], "customVal": {"ruleTypeId": MT_NUMBER, "value": str(value)}, "section": 0}


def maintainerr_groups(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """The four clean-up rule groups: movies and shows, never watched / not watched for a long time."""
    day = 86400
    g, never, long_ago, quiet = cfg["graceDays"], cfg["neverWatchedDays"], cfg["notWatchedDays"], cfg["newEpisodeQuietDays"]
    collection = {"deleteAfterDays": g, "keepLogsForMonths": 6, "visibleOnHome": False, "visibleOnRecommended": False}
    movie = {"dataType": "movie", "library": cfg["moviesLibrary"], "radarr": True}
    show = {"dataType": "show", "library": cfg["showsLibrary"], "sonarr": True}
    return [
        {**movie, "name": "Movies: never watched", "description": f"Added more than {never} days ago and nobody has watched it. Collected, then deleted after {g} days.",
         "rules": [maintainerr_rule(MT_ADD_DATE, MT_BEFORE, never * day, None), maintainerr_rule(MT_VIEW_COUNT, MT_EQUALS, 0, 0)], "collection": collection},
        {**movie, "name": "Movies: not watched for a long time", "description": f"Last watched more than {long_ago} days ago (and added that long ago). Collected, then deleted after {g} days.",
         "rules": [maintainerr_rule(MT_LAST_VIEWED, MT_BEFORE, long_ago * day, None), maintainerr_rule(MT_ADD_DATE, MT_BEFORE, long_ago * day, 0)], "collection": collection},
        {**show, "name": "Shows: never watched", "description": f"No episode watched and no new episode for {quiet} days (a running show is left alone). Collected, then deleted after {g} days.",
         "rules": [maintainerr_rule(MT_SHOW_VIEWS, MT_EQUALS, 0, None), maintainerr_rule(MT_SHOW_LAST_EPISODE_ADDED, MT_BEFORE, quiet * day, 0)], "collection": collection},
        {**show, "name": "Shows: not watched for a long time", "description": f"Last episode watched more than {long_ago} days ago and no new episode for {quiet} days. Collected, then deleted after {g} days.",
         "rules": [maintainerr_rule(MT_SHOW_LAST_WATCHED, MT_BEFORE, long_ago * day, None), maintainerr_rule(MT_SHOW_LAST_EPISODE_ADDED, MT_BEFORE, quiet * day, 0)], "collection": collection},
    ]


def maintainerr_save(client: Client, path: str, body: dict[str, Any], what: str) -> None:
    """Maintainerr answers 200 even when it refuses (`code` 0 + `message`, e.g. a failed connection test): that is an error here."""
    answer = client.call("POST", path, body)
    if isinstance(answer, dict) and answer.get("code") == 0:
        raise ApiError(f"POST {path}: {what}: {answer.get('message')}")


def maintainerr(cfg: dict[str, Any], keys: dict[str, str], jelly: Client | None, seerr_client: Client | None) -> Client:
    """Jellyfin, Radarr, Sonarr, Seerr, qBittorrent and the clean-up rules of Maintainerr, from what the cluster already knows."""
    client = Client(cfg["url"], "", "/api")
    wait_ready(client, "/health/ready")
    if jelly is not None:
        key = jellyfin_api_key(jelly)
        have = client.get("/settings/jellyfin")
        if (have.get("jellyfin_url") or "").rstrip("/") != cfg["jellyfin"].rstrip("/") or have.get("jellyfin_api_key") != key:
            maintainerr_save(client, "/settings/jellyfin", {"jellyfin_url": cfg["jellyfin"], "jellyfin_api_key": key}, "Jellyfin")
            log("maintainerr: Jellyfin connected")
    else:
        log("maintainerr: Jellyfin skipped (not set up yet)")
    for app in ("radarr", "sonarr"):
        wanted = cfg[app]
        existing = {r["serverName"]: r for r in client.get(f"/settings/{app}")}
        body = {"serverName": wanted["name"], "url": wanted["url"], "apiKey": keys[app]}
        have = existing.get(wanted["name"])
        if have is None:
            maintainerr_save(client, f"/settings/{app}", body, app)
            log(f"maintainerr: {app} connected")
        elif have["url"].rstrip("/") != wanted["url"].rstrip("/") or have["apiKey"] != keys[app]:
            client.call("PUT", f"/settings/{app}/{have['id']}", body)
            log(f"maintainerr: {app} updated")
    if seerr_client is not None:
        seerr_key = seerr_client.get("/settings/main")["apiKey"]
        have = client.get("/settings/seerr")
        if (have.get("url") or "").rstrip("/") != cfg["seerr"].rstrip("/") or have.get("api_key") != seerr_key:
            maintainerr_save(client, "/settings/seerr", {"url": cfg["seerr"], "api_key": seerr_key}, "Seerr")
            log("maintainerr: Seerr connected")
    download = cfg["downloadClient"]
    have = client.get("/settings/download-client")
    wanted_client = {"download_client_type": "qbittorrent", "download_client_url": download["url"], "download_client_username": "", "download_client_password": "",
                     "download_client_delete_data": download["deleteData"], "download_client_fallback_ratio": download["fallbackRatio"]}  # fmt: skip
    if any(have.get(k) != v for k, v in wanted_client.items() if k != "download_client_password"):
        maintainerr_save(client, "/settings/download-client", wanted_client, "qBittorrent")
        log("maintainerr: qBittorrent connected")
    # rule groups
    libraries = {lib["title"]: lib["id"] for lib in client.get("/media-server/libraries")} if jelly is not None else {}
    settings_ids = {app: {r["serverName"]: r["id"] for r in client.get(f"/settings/{app}")}.get(cfg[app]["name"]) for app in ("radarr", "sonarr")}
    existing_groups = {g["name"] for g in client.get("/rules")}
    for group in maintainerr_groups(cfg["rules"]):
        if group["name"] in existing_groups:
            continue
        library = libraries.get(group["library"])
        app = "radarr" if group.get("radarr") else "sonarr"
        if library is None or settings_ids[app] is None:
            log(f"maintainerr: rule group {group['name']!r} waits for the Jellyfin library {group['library']!r} and {app}")
            continue
        body = {
            "name": group["name"], "description": group["description"], "libraryId": library, "dataType": group["dataType"], "isActive": True, "useRules": True,
            "arrAction": 0, "forceSeerr": seerr_client is not None, "listExclusions": False, f"{app}SettingsId": settings_ids[app],
            "collection": group["collection"], "rules": group["rules"],
        }  # fmt: skip
        answer = client.call("POST", "/rules", body)
        if isinstance(answer, dict) and answer.get("code") == 0:
            raise ApiError(f"POST /rules: {group['name']}: {answer.get('message')}")
        log(f"maintainerr: rule group {group['name']!r} created")
    return client


def run(cfg: dict[str, Any], keys: dict[str, str]) -> int:
    failures = 0
    steps = [("qbittorrent", lambda: qbittorrent(cfg["qbittorrent"]))]
    steps += [(n, lambda n=n: servarr(n, cfg[n], keys[n])) for n in ("sonarr", "radarr")]
    steps += [("prowlarr", lambda: prowlarr(cfg["prowlarr"], keys)), ("bazarr", lambda: bazarr(cfg["bazarr"], keys))]
    admin = (os.environ.get("JELLYFIN_ADMIN_USERNAME", ""), os.environ.get("JELLYFIN_ADMIN_PASSWORD", ""))
    steps += [("jellyfin", lambda: jellyfin(cfg["jellyfin"], admin, os.environ.get("IPTV_TOKEN", ""))), ("seerr", lambda: seerr(cfg["seerr"], admin, keys)), ("seerr-adi", lambda: seerr(cfg["seerrAdi"], admin, keys)), ("cleanuparr", lambda: cleanuparr(cfg["cleanuparr"], keys))]
    results: dict[str, Client] = {}
    steps.append(("maintainerr", lambda: maintainerr(cfg["maintainerr"], keys, results.get("jellyfin"), results.get("seerr"))))
    steps.append(("jellyfin-notify", lambda: jellyfin_notify(cfg, keys, results.get("jellyfin"))))
    for name, step in steps:
        try:
            client = step()
            if client is not None:
                results[name] = client
                log(f"{name}: converged ({client.writes} write calls)")
        except (ApiError, KeyError) as error:
            failures += 1
            print(f"ERROR {name}: {error}", file=sys.stderr, flush=True)
    if "jellyfin" in results:
        try:
            restart_jellyfin(results["jellyfin"])
        except ApiError as error:
            failures += 1
            print(f"ERROR jellyfin restart: {error}", file=sys.stderr, flush=True)
    return 1 if failures else 0


def main() -> int:
    with open(os.environ.get("BOOTSTRAP_CONFIG", "/config/bootstrap.json")) as handle:
        cfg = json.load(handle)
    keys = {n: os.environ[f"{n.upper()}_API_KEY"] for n in ("sonarr", "radarr", "prowlarr", "bazarr")}
    return run(cfg, keys)


if __name__ == "__main__":
    sys.exit(main())
