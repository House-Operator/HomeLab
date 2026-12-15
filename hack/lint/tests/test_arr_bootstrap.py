"""arr-bootstrap (k8s/apps/media/media-stack/files/arr_bootstrap.py) against an in-process fake of the Servarr/qBittorrent APIs.

The real APIs were exercised with the pinned images (docs/media-architecture.md); this pins the behaviour that matters in CI:
a first run creates everything, a second run writes NOTHING, drift is repaired, masked secrets are not compared, a failing
target does not stop the others.
"""

from __future__ import annotations

import importlib.util
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "k8s/apps/media/media-stack/files/arr_bootstrap.py"
spec = importlib.util.spec_from_file_location("arr_bootstrap", SCRIPT)
assert spec and spec.loader
arr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(arr)


def schema(implementation: str, names: list[str], **extra: Any) -> dict[str, Any]:
    return {"implementation": implementation, "name": "", "fields": [{"name": n, "value": None} for n in names], "presets": [], **extra}


class Fake:
    """State of one app. Collections: path -> list; schemas: path -> list of schema objects."""

    def __init__(self, masked: bool = False) -> None:
        self.lists: dict[str, list[dict[str, Any]]] = {}
        self.schemas: dict[str, list[dict[str, Any]]] = {}
        self.single: dict[str, dict[str, Any]] = {}
        self.masked = masked
        self.calls: list[tuple[str, str]] = []
        self.fail: set[str] = set()
        self.fail_post: set[str] = set()
        self.settings: dict[str, dict[str, Any]] = {}  # Bazarr: section -> key -> typed value
        self.languages: list[dict[str, Any]] = []
        self.profiles: list[dict[str, Any]] = []


def serve(fake: Fake) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def reply(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode() if payload is not None else b""
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def body(self) -> Any:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.headers.get("Content-Type", "").startswith("application/x-www-form"):
                return {k: v[0] for k, v in parse_qs(raw.decode()).items()}
            return json.loads(raw) if raw else None

        def route(self) -> tuple[int, Any]:
            path = urlparse(self.path).path
            fake.calls.append((self.command, path))
            if any(path.endswith(f) for f in fake.fail) or (self.command == "POST" and path in fake.fail_post):
                return 500, {"error": "boom"}
            if path.startswith("/api/system/"):
                return self.bazarr(path)
            if path in fake.single:
                if self.command == "GET":
                    return 200, fake.single[path]
            if path.endswith(("/series/editor", "/movie/editor")) and self.command == "PUT":  # bulk editor: {seriesIds|movieIds, qualityProfileId}
                body = self.body()
                ids = body.get("seriesIds") or body.get("movieIds")
                for item in fake.lists[path.removesuffix("/editor")]:
                    if item["id"] in ids:
                        item["qualityProfileId"] = body["qualityProfileId"]
                return 202, []
            for base, items in fake.lists.items():
                if path == base and self.command == "GET":
                    out = json.loads(json.dumps(items))
                    if fake.masked:
                        for item in out:
                            for f in item.get("fields", []):
                                if f["name"] in {"apiKey", "password"} and f.get("value"):
                                    f["value"] = arr.MASK
                    return 200, out
                if path == base and self.command == "POST":
                    item = self.body()
                    item.setdefault("id", len(items) + 1)
                    items.append(item)
                    return 201, item
                if path.startswith(base + "/") and self.command == "PUT":
                    item = self.body()
                    items[:] = [item if i["id"] == item["id"] else i for i in items]
                    return 200, item
            for base, items in fake.schemas.items():
                if path == base + "/schema":
                    return 200, json.loads(json.dumps(items))
            parent = path.rsplit("/", 1)[0]
            if self.command == "PUT" and parent in fake.single:  # PUT /config/<name>/<id>
                fake.single[parent] = self.body()
                return 200, fake.single[parent]
            if path in {"/api/v2/torrents/createCategory", "/api/v2/torrents/editCategory", "/api/v2/app/setPreferences"}:
                form = self.body()
                if path.endswith("setPreferences"):
                    fake.single["/api/v2/app/preferences"].update(json.loads(form["json"]))
                else:
                    fake.single["/api/v2/torrents/categories"][form["category"]] = {"savePath": form["savePath"]}
                return 200, None
            return 404, {"error": f"no route {self.command} {path}"}

        def bazarr(self, path: str) -> tuple[int, Any]:
            if path == "/api/system/ping":
                return 200, {"status": "OK"}
            if path == "/api/system/languages" and self.command == "GET":
                return 200, fake.languages
            if path == "/api/system/languages/profiles" and self.command == "GET":
                return 200, fake.profiles
            if path == "/api/system/settings" and self.command == "GET":
                return 200, fake.settings
            if path == "/api/system/settings" and self.command == "POST":
                pairs = parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(), keep_blank_values=True)
                for field, values in pairs.items():
                    if field == "languages-enabled":
                        enabled = set(values)
                        for lang in fake.languages:
                            lang["enabled"] = lang["code2"] in enabled
                    elif field == "languages-profiles":
                        fake.profiles = json.loads(values[0])
                    else:
                        _, section, key = field.split("-", 2)
                        typed: list[Any] = [True if v == "true" else False if v == "false" else int(v) if v.isdigit() else v for v in values]
                        fake.settings.setdefault(section, {})[key] = typed if key == "enabled_providers" or len(typed) > 1 else typed[0]
                return 204, None
            return 404, {"error": f"no route {self.command} {path}"}

        def handle_any(self) -> None:
            self.reply(*self.route())

        do_GET = do_POST = do_PUT = handle_any  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def servarr_fake(category_field: str, masked: bool = False) -> Fake:
    fake = Fake(masked)
    fake.single["/api/v3/system/status"] = {"version": "x"}
    fake.lists["/api/v3/rootfolder"] = []
    fake.single["/api/v3/config/mediamanagement"] = {"id": 1, "copyUsingHardlinks": False, "deleteEmptyFolders": False}
    fake.single["/api/v3/config/downloadclient"] = {"id": 1, "enableCompletedDownloadHandling": False, "autoRedownloadFailed": True}
    fake.lists["/api/v3/downloadclient"] = []
    fake.schemas["/api/v3/downloadclient"] = [
        schema("QBittorrent", ["host", "port", "useSsl", category_field, "initialState", "password"]),
        schema("Other", ["x"]),
    ]
    fake.lists["/api/v3/qualityprofile"] = [{"id": 1, "name": "Any"}, {"id": 4, "name": "HD-1080p"}, {"id": 5, "name": "Ultra-HD"}, {"id": 7, "name": "HD Managed"}, {"id": 8, "name": "Mine"}]
    fake.lists["/api/v3/series" if category_field == "tvCategory" else "/api/v3/movie"] = [
        {"id": 1, "qualityProfileId": 4}, {"id": 2, "qualityProfileId": 5}, {"id": 3, "qualityProfileId": 7}, {"id": 4, "qualityProfileId": 8}
    ]
    fake.lists["/api/v3/notification"] = []
    fake.schemas["/api/v3/notification"] = [schema("MediaBrowser", ["host", "port", "useSsl", "urlBase", "apiKey", "notify", "updateLibrary"]), schema("Other", ["x"])]
    return fake


def prowlarr_fake(masked: bool = False) -> Fake:
    fake = Fake(masked)
    fake.single["/api/v1/system/status"] = {"version": "x"}
    fake.lists["/api/v1/tag"] = []
    fake.lists["/api/v1/appprofile"] = [{"id": 1, "name": "Standard"}]
    fake.lists["/api/v1/indexerproxy"] = []
    fake.schemas["/api/v1/indexerproxy"] = [schema("FlareSolverr", ["host", "requestTimeout"])]
    fake.lists["/api/v1/applications"] = []
    fake.schemas["/api/v1/applications"] = [
        schema("Sonarr", ["prowlarrUrl", "baseUrl", "apiKey"]),
        schema("Radarr", ["prowlarrUrl", "baseUrl", "apiKey"]),
    ]
    fake.lists["/api/v1/indexer"] = []
    fake.schemas["/api/v1/indexer"] = [
        {"definitionName": "eztv", "name": "EZTV", "fields": [{"name": "torrentBaseSettings.appMinimumSeeders", "value": None}], "presets": [], "tags": []},
        {"definitionName": "yts", "name": "YTS", "fields": [{"name": "torrentBaseSettings.appMinimumSeeders", "value": None}], "presets": [], "tags": []},
    ]
    return fake


def bazarr_fake() -> Fake:
    fake = Fake()
    fake.languages = [{"code2": c, "name": c, "enabled": c == "de"} for c in ("en", "bg", "de")]
    return fake


def qb_fake() -> Fake:
    fake = Fake()
    fake.single["/api/v2/app/version"] = {"v": 1}
    fake.single["/api/v2/app/preferences"] = {"save_path": "/downloads", "auto_tmm_enabled": False}
    fake.single["/api/v2/torrents/categories"] = {}
    return fake


class CleanuparrFake:
    """Cleanuparr 2.11 as seen in a lab container: setup -> login (bearer token) -> /api/configuration/*; trusted networks need no token."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.account: dict[str, str] | None = None
        self.completed = False
        self.logins = 0
        self.general: dict[str, Any] = {"dryRun": False, "httpTimeout": 100, "log": {"level": "Information"}, "auth": {"disableAuthForLocalAddresses": False, "trustForwardedHeaders": False, "trustedNetworks": []}}
        self.apps: dict[str, dict[str, Any]] = {"sonarr": {"instances": []}, "radarr": {"instances": []}}
        self.clients: list[dict[str, Any]] = []
        self.cleaner: dict[str, Any] = {"enabled": False, "cronExpression": "0 0 * * * ?", "downloadingMetadataMaxStrikes": 0, "errored": {"maxStrikes": 0, "ignorePrivate": False}, "failedImport": {"maxStrikes": 0}}
        self.stall: list[dict[str, Any]] = []
        self.download_cleaner: dict[str, Any] = {"enabled": False, "cronExpression": "0 0 * * * ?", "useAdvancedScheduling": False, "ignoredDownloads": [], "clients": []}
        self.seeding: list[dict[str, Any]] = []
        self.seeker: dict[str, Any] = {"searchEnabled": True, "searchInterval": 30, "proactiveSearchEnabled": False, "postReleaseGraceHours": 6, "useRoundRobin": True}
        off = {"enabled": False, "blocklistType": "Blacklist", "blocklistPath": None}
        self.blocker: dict[str, Any] = {"enabled": False, "cronExpression": "0/5 * * * * ?", "useAdvancedScheduling": False, "ignorePrivate": False, "deletePrivate": False, "processNoContentId": False,
                                        "deleteIfAnyFileBlocked": False, "sonarr": dict(off), "radarr": dict(off), "lidarr": dict(off), "ignoredDownloads": []}  # fmt: skip
        self.sync: dict[str, Any] = {"enabled": False, "cronExpression": "0 0 * * * ?", "blacklistPath": None}
        self.seeker_instances: dict[str, dict[str, Any]] = {}  # per arr instance id, as the real defaults: disabled until switched on

    def seeker_view(self) -> dict[str, Any]:
        for app, config in self.apps.items():
            for i in config["instances"]:
                self.seeker_instances.setdefault(i["id"], {"arrInstanceId": i["id"], "instanceName": app.title(), "enabled": False, "monitoredOnly": True, "activeDownloadLimit": 3,
                                                           "minCycleTimeDays": 7, "ignoreStruckDownloads": False, "restUnitsEnabled": False, "restMaxDays": 30})  # fmt: skip
        return {**self.seeker, "instances": list(self.seeker_instances.values())}

    def bypass(self) -> bool:
        return bool(self.general["auth"]["disableAuthForLocalAddresses"] and self.general["auth"]["trustedNetworks"])

    def __call__(self, method: str, path: str, query: dict[str, str], body: Any, headers: Any) -> tuple[int, Any, dict[str, str]]:
        self.calls.append((method, path))
        status, payload = self.route(method, path, body, headers)
        return status, payload, {}

    def route(self, method: str, path: str, body: Any, headers: Any) -> tuple[int, Any]:  # noqa: C901, PLR0911, PLR0912
        if path == "/api/auth/status":
            return 200, {"setupCompleted": self.completed, "authBypassActive": self.bypass()}
        if path == "/api/auth/setup/account":
            self.account = {"username": body["username"], "password": body["password"]}
            return 201, {"userId": "1"}
        if path == "/api/auth/setup/complete":
            self.completed = True
            return 200, {"message": "Setup complete"}
        if path == "/api/auth/login":
            if body != self.account:
                return 401, {"title": "Invalid credentials"}
            self.logins += 1
            return 200, {"requiresTwoFactor": False, "tokens": {"accessToken": "jwt-token"}}
        if not (self.bypass() or headers.get("Authorization") == "Bearer jwt-token"):
            return 401, {"title": "Unauthorized"}
        if path == "/api/configuration/general":
            if method == "PUT":
                self.general = body
            return 200, self.general
        for app, config in self.apps.items():
            if path == f"/api/configuration/{app}":
                return 200, {"type": app.title(), "instances": config["instances"]}
            if path == f"/api/configuration/{app}/instances" and method == "POST":
                config["instances"].append({"id": f"{app}-{len(config['instances'])}", **body, "url": body["url"] + "/", "apiKey": "\u2022\u2022\u2022\u2022"})
                return 201, config["instances"][-1]
            if path.startswith(f"/api/configuration/{app}/instances/") and method == "PUT":
                config["instances"][:] = [{**i, **body, "id": i["id"], "apiKey": "\u2022\u2022\u2022\u2022"} if path.endswith(i["id"]) else i for i in config["instances"]]
                return 200, {}
        if path == "/api/configuration/download_client":
            if method == "POST":
                self.clients.append({"id": f"c{len(self.clients)}", **body})
                return 201, self.clients[-1]
            return 200, {"clients": self.clients}
        if path.startswith("/api/configuration/download_client/") and method == "PUT":
            self.clients[:] = [{**c, **body} if path.endswith(c["id"]) else c for c in self.clients]
            return 200, {}
        if path == "/api/configuration/queue_cleaner":
            if method == "PUT":
                self.cleaner = body
            return 200, self.cleaner
        if path == "/api/queue-rules/stall":
            if method == "POST":
                self.stall.append({"id": f"r{len(self.stall)}", **body})
                return 201, self.stall[-1]
            return 200, self.stall
        if path.startswith("/api/queue-rules/stall/") and method == "PUT":
            self.stall[:] = [body if path.endswith(r["id"]) else r for r in self.stall]
            return 200, {}
        if path == "/api/configuration/download_cleaner":
            if method == "PUT":
                self.download_cleaner = {**self.download_cleaner, **body}
            return 200, self.download_cleaner
        if path == "/api/configuration/malware_blocker":
            if method == "PUT":
                if body["enabled"] and not (body["sonarr"]["enabled"] or body["radarr"]["enabled"]):
                    return 400, {"title": "At least one blocklist must be configured when Malware Blocker is enabled"}
                self.blocker = body
            return 200, self.blocker
        if path == "/api/configuration/blacklist_sync":
            if method == "PUT":
                if body["enabled"] and not body["blacklistPath"]:
                    return 400, {"title": "Blacklist sync is enabled but the path is not configured"}
                self.sync = body
            return 200, self.sync
        if path == "/api/configuration/seeker":
            if method == "PUT":
                if body["proactiveSearchEnabled"] and not any(i["enabled"] for i in body["instances"]):
                    return 400, {"title": "proactive search needs an enabled instance"}
                self.seeker_instances = {i["arrInstanceId"]: i for i in body["instances"]}
                self.seeker = {k: v for k, v in body.items() if k != "instances"}
            return 200, self.seeker_view()
        if path.startswith("/api/seeding-rules/") and method == "GET":
            if not any(path.endswith(c["id"]) for c in self.clients):
                return 404, {"title": "client not found"}
            return 200, self.seeding
        if path.startswith("/api/seeding-rules/") and method == "POST":
            if not any(path.endswith(c["id"]) for c in self.clients):
                return 404, {"title": "client not found"}
            self.seeding.append({"id": f"s{len(self.seeding)}", "priority": len(self.seeding) + 1, "trackerPatterns": [], "tagsAny": [], "tagsAll": [], **body})
            return 201, self.seeding[-1]
        if path.startswith("/api/seeding-rules/") and method == "PUT":
            self.seeding[:] = [{**r, **body, "id": r["id"], "priority": r["priority"]} if path.endswith(r["id"]) else r for r in self.seeding]
            return 200, {}
        return 404, {"error": f"no route {method} {path}"}


class MaintainerrFake:
    """Maintainerr 3.34 as seen in a lab container (real Jellyfin, Radarr, Sonarr, qBittorrent behind it): settings are saved with `code` 1/0
    in a 200 answer, the rule groups are listed by name, libraries come from the media server."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.jellyfin: dict[str, Any] = {"jellyfin_url": None, "jellyfin_api_key": None, "jellyfin_user_id": None}
        self.arr: dict[str, list[dict[str, Any]]] = {"radarr": [], "sonarr": []}
        self.seerr: dict[str, Any] = {"api_key": None, "url": None}
        self.download: dict[str, Any] = {"download_client_type": None, "download_client_url": "", "download_client_username": "", "download_client_password": "", "download_client_delete_data": True, "download_client_fallback_ratio": 0.5}
        self.libraries = [{"id": "lib-movies", "title": "Movies", "type": "movie"}, {"id": "lib-shows", "title": "Shows", "type": "show"}]
        self.groups: list[dict[str, Any]] = []
        self.refuse: str | None = None  # a setting name whose save is refused (a failed connection test)

    def __call__(self, method: str, path: str, query: dict[str, str], body: Any, headers: Any) -> tuple[int, Any, dict[str, str]]:
        self.calls.append((method, path))
        status, payload = self.route(method, path.removeprefix("/api"), body)
        return status, payload, {}

    def saved(self, name: str) -> dict[str, Any]:
        return {"status": "NOK", "code": 0, "message": f"{name}: connection test failed"} if self.refuse == name else {"status": "OK", "code": 1, "message": "Success"}

    def route(self, method: str, path: str, body: Any) -> tuple[int, Any]:  # noqa: C901, PLR0911
        if path == "/health/ready":
            return 200, {"status": "ok"}
        if path == "/settings/jellyfin":
            if method == "POST":
                if self.refuse == "Jellyfin":
                    return 200, self.saved("Jellyfin")
                self.jellyfin = {**body, "jellyfin_user_id": "admin-id"}
                return 200, self.saved("Jellyfin")
            return 200, self.jellyfin
        for app in ("radarr", "sonarr"):
            if path == f"/settings/{app}":
                if method == "POST":
                    if self.refuse == app:
                        return 200, self.saved(app)
                    self.arr[app].append({"id": len(self.arr[app]) + 1, **body})
                    return 200, self.saved(app)
                return 200, self.arr[app]
            if path.startswith(f"/settings/{app}/") and method == "PUT":
                self.arr[app] = [{**a, **body} if path.endswith(f"/{a['id']}") else a for a in self.arr[app]]
                return 200, self.saved(app)
        if path == "/settings/seerr":
            if method == "POST":
                self.seerr = body
                return 200, self.saved("Seerr")
            return 200, self.seerr
        if path == "/settings/download-client":
            if method == "POST":
                if self.refuse == "qBittorrent":
                    return 200, self.saved("qBittorrent")
                self.download = body
                return 200, self.saved("qBittorrent")
            return 200, self.download
        if path == "/media-server/libraries":
            return 200, self.libraries
        if path == "/rules" and method == "POST":
            if not any(lib["id"] == body["libraryId"] for lib in self.libraries):
                return 502, {"message": "library not found"}
            self.groups.append({"id": len(self.groups) + 1, **body})
            return 201, {"code": 1, "result": "Success", "message": "Success"}
        if path == "/rules":
            return 200, self.groups
        return 404, {"error": f"no route {method} {path}"}


@pytest.fixture
def world():
    fakes = {"qb": qb_fake(), "sonarr": servarr_fake("tvCategory"), "radarr": servarr_fake("movieCategory"), "prowlarr": prowlarr_fake(), "bazarr": bazarr_fake()}
    servers = {name: serve(fake) for name, fake in fakes.items()}
    fakes["jellyfin"], fakes["seerr"], fakes["cleanuparr"], fakes["maintainerr"] = JellyfinFake(), SeerrFake({"radarr": ["Any", "HD Bluray + WEB"], "sonarr": ["WEB-1080p"]}), CleanuparrFake(), MaintainerrFake()
    fakes["seerr-adi"] = SeerrFake({"radarr": ["Any", "HD Bluray + WEB"], "sonarr": ["WEB-1080p"]})
    fakes["jellyfin"].add_user("adi")
    servers.update({name: serve_script(fakes[name]) for name in ("jellyfin", "seerr", "seerr-adi")})
    servers["cleanuparr"] = serve_script(fakes["cleanuparr"])
    servers["maintainerr"] = serve_script(fakes["maintainerr"])
    url = {name: f"http://127.0.0.1:{s.server_address[1]}" for name, s in servers.items()}
    cfg = {
        "qbittorrent": {"url": url["qb"], "preferences": {"save_path": "/data/torrents", "auto_tmm_enabled": True}, "categories": {"tv": "/data/torrents/tv", "movies": "/data/torrents/movies"}},
        "sonarr": {"url": url["sonarr"], "profile": {"name": "HD Managed", "adoptFrom": ["Any", "HD-1080p", "Ultra-HD", "Absent"]}, "rootFolders": ["/data/media/tv"], "mediaManagement": {"copyUsingHardlinks": True, "deleteEmptyFolders": True}, "completedDownloadHandling": {"enableCompletedDownloadHandling": True}, "downloadClient": {"name": "qBittorrent", "host": "qbittorrent", "port": 8080, "categoryField": "tvCategory", "category": "tv", "removeCompleted": False}},
        "radarr": {"url": url["radarr"], "profile": {"name": "HD Managed", "adoptFrom": ["Any", "HD-1080p", "Ultra-HD", "Absent"]}, "rootFolders": ["/data/media/movies"], "mediaManagement": {"copyUsingHardlinks": True, "deleteEmptyFolders": True}, "completedDownloadHandling": {"enableCompletedDownloadHandling": True}, "downloadClient": {"name": "qBittorrent", "host": "qbittorrent", "port": 8080, "categoryField": "movieCategory", "category": "movies", "removeCompleted": False}},
        "prowlarr": {"url": url["prowlarr"], "selfUrl": "http://prowlarr:9696", "flaresolverr": {"tag": "flaresolverr", "url": "http://flaresolverr:8191/", "timeout": 60}, "applications": [{"name": "Sonarr", "url": "http://sonarr:8989"}, {"name": "Radarr", "url": "http://radarr:7878"}], "indexers": [{"definition": "eztv", "flaresolverr": True}, {"definition": "yts", "flaresolverr": False}]},
        "jellyfin": jellyfin_cfg(url["jellyfin"]), "seerr": seerr_cfg(url["seerr"]), "seerrAdi": {**seerr_cfg(url["seerr-adi"]), "main": {"defaultPermissions": 32}, "ageGate": {"country": "US", "allowed": ["G", "PG", "TV-Y", "TV-PG"], "approveAllowed": False}, "adultFilter": {"pages": 25, "schedule": "0 30 1 * * *", "keywords": ["erotic movie", "nudity", "gore", "no such keyword"]}},
        "cleanuparr": {"url": url["cleanuparr"], "trustedNetworks": ["10.244.0.0/16"], "sonarr": {"name": "Sonarr", "url": "http://sonarr:8989", "version": 4}, "radarr": {"name": "Radarr", "url": "http://radarr:7878", "version": 6}, "downloadClient": {"name": "qBittorrent", "host": "http://qbittorrent:8080"}, "queueCleaner": {"cronExpression": "0 0/5 * * * ?", "downloadingMetadataMaxStrikes": 6, "stalledMaxStrikes": 6, "erroredMaxStrikes": 3, "failedImportMaxStrikes": 6, "stalledRuleName": "Stalled public torrents"}, "downloadCleaner": {"cronExpression": "0 0 * * * ?", "ruleName": "Seed to ratio 1.0 or one day", "categories": ["tv", "movies"], "maxRatio": 1.0, "minSeedTimeHours": 0, "maxSeedTimeHours": 24, "action": "Stop", "deleteSourceFiles": False}, "malwareBlocker": {"cronExpression": "0 0/5 * * * ?", "blocklistUrl": "https://lists.example/blacklist_permissive", "ignorePrivate": True, "deletePrivate": False, "processNoContentId": False, "deleteIfAnyFileBlocked": False}, "blacklistSync": {"blocklistUrl": "https://lists.example/blacklist_permissive"}, "seeker": {"proactive": True, "intervalMinutes": 30, "postReleaseGraceHours": 6, "activeDownloadLimit": 0, "minCycleDays": 3, "ignoreStruckDownloads": True, "restUnits": True, "restMaxDays": 14}},
        "maintainerr": {"url": url["maintainerr"], "jellyfin": "http://jellyfin:8096", "seerr": "http://seerr:5055", "radarr": {"name": "Radarr", "url": "http://radarr:7878"}, "sonarr": {"name": "Sonarr", "url": "http://sonarr:8989"}, "downloadClient": {"url": "http://qbittorrent:8080", "deleteData": True, "fallbackRatio": 1.0}, "rules": {"moviesLibrary": "Movies", "showsLibrary": "Shows", "graceDays": 30, "neverWatchedDays": 180, "notWatchedDays": 365, "newEpisodeQuietDays": 180}},
        "bazarr": {"url": url["bazarr"], "languages": ["en", "bg"], "profileId": 1, "profileName": "English + Bulgarian", "providers": ["podnapisi", "subssabbz", "subf2m"], "subf2mUserAgent": "Mozilla/5.0 test", "general": {"minimum_score": 80, "use_embedded_subs": True}, "sonarr": {"host": "sonarr", "port": 8989}, "radarr": {"host": "radarr", "port": 7878}},
    }
    keys = {"sonarr": "s" * 32, "radarr": "r" * 32, "prowlarr": "p" * 32, "bazarr": "b" * 32}
    yield fakes, cfg, keys
    for server in servers.values():
        server.shutdown()


def writes(fake: Fake) -> list[tuple[str, str]]:
    return [(m, p) for m, p in fake.calls if m != "GET"]


def test_first_run_wires_everything_and_the_second_run_writes_nothing(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    assert arr.run(cfg, keys) == 0
    sonarr, prowlarr = fakes["sonarr"], fakes["prowlarr"]
    assert [r["path"] for r in sonarr.lists["/api/v3/rootfolder"]] == ["/data/media/tv"]
    assert sonarr.single["/api/v3/config/mediamanagement"]["copyUsingHardlinks"] is True
    (client,) = sonarr.lists["/api/v3/downloadclient"]
    fields = {f["name"]: f["value"] for f in client["fields"]}
    assert (client["name"], fields["host"], fields["tvCategory"]) == ("qBittorrent", "qbittorrent", "tv")
    assert client["removeCompletedDownloads"] is False and client["enable"] is True
    assert fakes["qb"].single["/api/v2/app/preferences"]["save_path"] == "/data/torrents"
    assert set(fakes["qb"].single["/api/v2/torrents/categories"]) == {"tv", "movies"}
    assert [t["label"] for t in prowlarr.lists["/api/v1/tag"]] == ["flaresolverr"]
    (proxy,) = prowlarr.lists["/api/v1/indexerproxy"]
    assert proxy["tags"] == [1]
    assert {a["name"] for a in prowlarr.lists["/api/v1/applications"]} == {"Sonarr", "Radarr"}
    by_def = {i["definitionName"]: i for i in prowlarr.lists["/api/v1/indexer"]}
    assert by_def["eztv"]["tags"] == [1] and by_def["yts"]["tags"] == [] and by_def["yts"]["appProfileId"] == 1
    assert "created" in capsys.readouterr().out
    for fake in fakes.values():
        fake.calls.clear()
    assert arr.run(cfg, keys) == 0
    assert all(writes(fake) == [] for fake in fakes.values()), {n: writes(f) for n, f in fakes.items()}


def test_drift_is_repaired_and_unmanaged_fields_are_left_alone(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    arr.run(cfg, keys)
    sonarr = fakes["sonarr"]
    sonarr.single["/api/v3/config/mediamanagement"]["copyUsingHardlinks"] = False  # someone switched it off in the UI
    sonarr.single["/api/v3/config/mediamanagement"]["recycleBin"] = "/data/recycle"  # not ours: must survive
    sonarr.lists["/api/v3/downloadclient"][0]["fields"][-1]["value"] = "tampered"
    fakes["qb"].single["/api/v2/app/preferences"]["auto_tmm_enabled"] = False
    for fake in fakes.values():
        fake.calls.clear()
    assert arr.run(cfg, keys) == 0
    media = sonarr.single["/api/v3/config/mediamanagement"]
    assert media["copyUsingHardlinks"] is True and media["recycleBin"] == "/data/recycle"
    assert fakes["qb"].single["/api/v2/app/preferences"]["auto_tmm_enabled"] is True


def test_items_on_stock_profiles_move_to_the_managed_hd_profile_and_your_own_profile_is_left_alone(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    assert arr.run(cfg, keys) == 0
    for app, kind in (("sonarr", "series"), ("radarr", "movie")):
        assert [i["qualityProfileId"] for i in fakes[app].lists[f"/api/v3/{kind}"]] == [7, 7, 7, 8], app  # 4 = "Mine" stays
    assert "2 series moved to the HD Managed profile" in capsys.readouterr().out
    fakes["sonarr"].calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(fakes["sonarr"]) == [], "converged: nothing to move"


def test_profile_adoption_waits_for_configarr_to_create_the_profile(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fakes["radarr"].lists["/api/v3/qualityprofile"] = [p for p in fakes["radarr"].lists["/api/v3/qualityprofile"] if p["name"] != "HD Managed"]
    assert arr.run(cfg, keys) == 0
    assert [i["qualityProfileId"] for i in fakes["radarr"].lists["/api/v3/movie"]] == [4, 5, 7, 8]
    assert "profile HD Managed does not exist yet" in capsys.readouterr().out


def test_bazarr_gets_both_languages_a_default_profile_and_the_arr_connections(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    assert arr.run(cfg, keys) == 0
    bazarr = fakes["bazarr"]
    assert sorted(lang["code2"] for lang in bazarr.languages if lang["enabled"]) == ["bg", "en"]  # the stray "de" is switched off
    (profile,) = bazarr.profiles
    assert [i["language"] for i in profile["items"]] == ["en", "bg"] and profile["name"] == "English + Bulgarian"
    assert all({"hi", "forced", "audio_exclude", "audio_only_include"} <= set(i) for i in profile["items"]), "Bazarr 1.6's indexer needs every flag"
    general = bazarr.settings["general"]
    # every NEW series and movie gets the profile, i.e. subtitles in both languages without touching anything
    assert general["serie_default_enabled"] is True and general["serie_default_profile"] == 1
    assert general["movie_default_enabled"] is True and general["movie_default_profile"] == 1
    assert general["enabled_providers"] == ["podnapisi", "subssabbz", "subf2m"] and general["minimum_score"] == 80
    assert bazarr.settings["sonarr"] == {"ip": "sonarr", "port": 8989, "apikey": "s" * 32, "base_url": "", "ssl": False}
    assert bazarr.settings["radarr"]["apikey"] == "r" * 32
    assert "opensubtitlescom" not in bazarr.settings and "opensubtitles.com not enabled" in capsys.readouterr().out


def test_a_bazarr_profile_written_without_the_audio_only_include_flag_is_completed(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    assert arr.run(cfg, keys) == 0
    bazarr = fakes["bazarr"]
    for item in bazarr.profiles[0]["items"]:  # what an older bootstrap left behind: the indexer raised KeyError 'audio_only_include' hourly
        del item["audio_only_include"]
    assert arr.run(cfg, keys) == 0
    assert all(i["audio_only_include"] == "False" for i in bazarr.profiles[0]["items"])
    bazarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(bazarr) == []


def test_opensubtitles_is_enabled_only_when_its_credentials_exist(world, monkeypatch) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    monkeypatch.setenv("OPENSUBTITLES_USERNAME", "alice")
    monkeypatch.setenv("OPENSUBTITLES_PASSWORD", "pw")
    assert arr.run(cfg, keys) == 0
    bazarr = fakes["bazarr"]
    assert bazarr.settings["general"]["enabled_providers"] == ["podnapisi", "subssabbz", "subf2m", "opensubtitlescom"]
    assert bazarr.settings["subf2m"]["user_agent"] == "Mozilla/5.0 test", "subf2m is throttled without a User-Agent"
    assert bazarr.settings["opensubtitlescom"]["username"] == "alice"
    bazarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(bazarr) == []


def prowlarr_with_p2pbg(cfg: dict[str, Any]) -> None:
    cfg["prowlarr"]["indexers"].append({"definition": "p2pbg", "flaresolverr": False, "priority": 10, "credentials": {"username": "P2PBG_USERNAME", "password": "P2PBG_PASSWORD"}})


def test_dozens_of_indexers_cost_one_read_of_the_list_and_one_of_the_multi_megabyte_catalogue(world) -> None:  # noqa: ANN001
    """~70 indexers: the loop used to GET /indexer (and, for each new one, the whole definition catalogue) once per indexer."""
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    names = [f"site{i}" for i in range(40)]
    prowlarr.schemas["/api/v1/indexer"] += [{"definitionName": n, "name": n, "fields": [], "presets": [], "tags": []} for n in names]
    cfg["prowlarr"]["indexers"] += [{"definition": n, "flaresolverr": False, "priority": 40} for n in names]
    cfg["prowlarr"]["newIndexersPerRun"] = 100
    assert arr.run(cfg, keys) == 0
    assert {i["definitionName"] for i in prowlarr.lists["/api/v1/indexer"]} == {"eztv", "yts", *names}
    assert prowlarr.calls.count(("GET", "/api/v1/indexer/schema")) == 1 and prowlarr.calls.count(("GET", "/api/v1/indexer")) == 1
    prowlarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(prowlarr) == []
    assert ("GET", "/api/v1/indexer/schema") not in prowlarr.calls, "converged: the catalogue is not even fetched"


def test_an_existing_indexer_gets_the_flaresolverr_tag_added_and_nothing_else_is_touched(world) -> None:  # noqa: ANN001
    """An indexer created without the tag (before it was known to need it) is switched to FlareSolverr by the next run; the owner's tuning stays."""
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    cfg["prowlarr"]["indexers"] = [{"definition": "yts", "flaresolverr": False}]
    assert arr.run(cfg, keys) == 0
    (yts,) = [i for i in prowlarr.lists["/api/v1/indexer"] if i["definitionName"] == "yts"]
    assert yts["tags"] == []
    yts["priority"] = 33  # the owner tuned it in the UI
    cfg["prowlarr"]["indexers"] = [{"definition": "yts", "flaresolverr": True}]
    assert arr.run(cfg, keys) == 0
    (yts,) = [i for i in prowlarr.lists["/api/v1/indexer"] if i["definitionName"] == "yts"]
    (tag,) = prowlarr.lists["/api/v1/tag"]
    assert yts["tags"] == [tag["id"]] and yts["priority"] == 33
    prowlarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(prowlarr) == [], "converged: the tag is there, nothing to write"


def seeders(fake: Fake, definition: str) -> Any:
    (item,) = [i for i in fake.lists["/api/v1/indexer"] if i["definitionName"] == definition]
    return {f["name"]: f["value"] for f in item["fields"]}["torrentBaseSettings.appMinimumSeeders"]


def test_dead_torrents_are_kept_out_by_a_minimum_of_seeders_that_an_indexer_can_override(world) -> None:  # noqa: ANN001
    """Prowlarr's sync profile says 1; a new indexer gets `minimumSeeders`, one that reports no real seeder count (Zamunda LIFE) keeps 1."""
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    cfg["prowlarr"]["minimumSeeders"] = 3
    cfg["prowlarr"]["indexers"] = [{"definition": "eztv", "flaresolverr": True}, {"definition": "yts", "flaresolverr": False, "minimumSeeders": 1}]
    assert arr.run(cfg, keys) == 0
    assert (seeders(prowlarr, "eztv"), seeders(prowlarr, "yts")) == (3, 1)
    prowlarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(prowlarr) == []


def test_existing_indexers_get_the_minimum_only_while_they_have_none_and_the_owners_value_stays(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    cfg["prowlarr"]["indexers"] = [{"definition": "eztv", "flaresolverr": True}, {"definition": "yts", "flaresolverr": False}]
    assert arr.run(cfg, keys) == 0  # created before the minimum was known: both unset
    assert (seeders(prowlarr, "eztv"), seeders(prowlarr, "yts")) == (None, None)
    for item in prowlarr.lists["/api/v1/indexer"]:
        if item["definitionName"] == "yts":
            item["fields"][0]["value"] = 10  # the owner chose 10 in Prowlarr's UI
    cfg["prowlarr"]["minimumSeeders"] = 3
    assert arr.run(cfg, keys) == 0
    assert (seeders(prowlarr, "eztv"), seeders(prowlarr, "yts")) == (3, 10)
    assert "indexer eztv minimum seeders 3" in capsys.readouterr().out
    prowlarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(prowlarr) == []


def test_the_minimum_seeders_changes_share_the_per_run_budget_so_the_job_deadline_holds(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    cfg["prowlarr"]["indexers"] = [{"definition": "eztv", "flaresolverr": False}, {"definition": "yts", "flaresolverr": False}]
    assert arr.run(cfg, keys) == 0
    cfg["prowlarr"].update({"minimumSeeders": 3, "newIndexersPerRun": 1})
    assert arr.run(cfg, keys) == 0
    assert sorted(x is None for x in (seeders(prowlarr, "eztv"), seeders(prowlarr, "yts"))) == [False, True]
    assert "1 more indexers follow in the next runs" in capsys.readouterr().out
    assert arr.run(cfg, keys) == 0 and seeders(prowlarr, "eztv") == seeders(prowlarr, "yts") == 3


def test_new_indexers_are_created_in_batches_so_one_run_stays_inside_the_job_deadline(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    names = [f"site{i}" for i in range(25)]
    prowlarr.schemas["/api/v1/indexer"] += [{"definitionName": n, "name": n, "fields": [], "presets": [], "tags": []} for n in names]
    cfg["prowlarr"]["indexers"] += [{"definition": n, "flaresolverr": False} for n in names]
    cfg["prowlarr"]["newIndexersPerRun"] = 10
    counts = []
    for _ in range(4):
        assert arr.run(cfg, keys) == 0
        counts.append(len(prowlarr.lists["/api/v1/indexer"]))
    assert counts == [10, 20, 27, 27], "10 per run (eztv and yts count), the rest in the following runs, then nothing more to do"
    assert "more indexers follow in the next runs" in capsys.readouterr().out


def test_a_stock_indexer_replaced_by_our_own_definition_is_switched_off_not_deleted(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    prowlarr.lists["/api/v1/indexer"].append({"id": 50, "definitionName": "p2pbg", "name": "P2PBG", "enable": True, "fields": [], "tags": []})
    cfg["prowlarr"]["disable"] = ["p2pbg"]
    assert arr.run(cfg, keys) == 0
    (stock,) = [i for i in prowlarr.lists["/api/v1/indexer"] if i["definitionName"] == "p2pbg"]
    assert stock["enable"] is False and stock["id"] == 50
    prowlarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(prowlarr) == [], "converged: nothing to switch off"


def test_a_private_indexer_without_credentials_is_skipped_not_failed(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    prowlarr_with_p2pbg(cfg)
    assert arr.run(cfg, keys) == 0
    assert "p2pbg" not in {i["definitionName"] for i in fakes["prowlarr"].lists["/api/v1/indexer"]}
    assert "indexer p2pbg skipped: credentials not set" in capsys.readouterr().out


def test_a_private_indexer_with_credentials_is_created_and_updated_when_the_password_changes(world, monkeypatch) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    prowlarr = fakes["prowlarr"]
    prowlarr.schemas["/api/v1/indexer"].append({"definitionName": "p2pbg", "name": "p2pbg", "fields": [{"name": "username", "value": None}, {"name": "password", "value": None}], "presets": [], "tags": []})
    prowlarr_with_p2pbg(cfg)
    monkeypatch.setenv("P2PBG_USERNAME", "alice")
    monkeypatch.setenv("P2PBG_PASSWORD", "pw1")
    assert arr.run(cfg, keys) == 0
    created = next(i for i in prowlarr.lists["/api/v1/indexer"] if i["definitionName"] == "p2pbg")
    assert created["priority"] == 10 and {f["name"]: f["value"] for f in created["fields"]} == {"username": "alice", "password": "pw1"}
    prowlarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(prowlarr) == []  # converged: nothing is rewritten
    monkeypatch.setenv("P2PBG_PASSWORD", "pw2")  # the owner re-sealed the credentials
    assert arr.run(cfg, keys) == 0
    updated = next(i for i in prowlarr.lists["/api/v1/indexer"] if i["definitionName"] == "p2pbg")
    assert {f["name"]: f["value"] for f in updated["fields"]}["password"] == "pw2"


def test_masked_secrets_are_not_compared_so_a_converged_run_stays_silent() -> None:
    fake = prowlarr_fake(masked=True)
    server = serve(fake)
    try:
        client = arr.Client(f"http://127.0.0.1:{server.server_address[1]}", "k", "/api/v1")
        fields = {"prowlarrUrl": "http://prowlarr:9696", "baseUrl": "http://sonarr:8989", "apiKey": "s" * 32}
        assert arr.ensure_object(client, "/applications", "Sonarr", "Sonarr", fields) == "created"
        fake.calls.clear()
        assert arr.ensure_object(client, "/applications", "Sonarr", "Sonarr", fields) == "ok"  # apiKey comes back as ********
        assert writes(fake) == []
    finally:
        server.shutdown()


def test_a_failing_target_does_not_stop_the_others_and_fails_the_job(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fakes["sonarr"].fail.add("/rootfolder")
    assert arr.run(cfg, keys) == 1
    captured = capsys.readouterr()
    assert "ERROR sonarr" in captured.err and "boom" in captured.err
    assert [i["definitionName"] for i in fakes["prowlarr"].lists["/api/v1/indexer"]] == ["eztv", "yts"]  # the later targets still ran


def test_an_unknown_field_after_an_app_upgrade_is_an_error_not_a_silent_skip() -> None:
    item = {"name": "x", "fields": [{"name": "host", "value": "a"}]}
    with pytest.raises(arr.ApiError, match="no field"):
        arr.set_fields(item, {"host": "a", "newName": 1})


def test_an_unreachable_public_indexer_is_a_warning_not_a_failed_job(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fakes["prowlarr"].fail_post.add("/api/v1/indexer")
    assert arr.run(cfg, keys) == 0
    out = capsys.readouterr().out
    assert "WARN prowlarr: indexer eztv not created" in out and "WARN prowlarr: indexer yts not created" in out
    assert fakes["prowlarr"].lists["/api/v1/indexer"] == []


# --- Jellyfin and Seerr: stateful in-process fakes (wizard, sessions, libraries, settings) ----------------------------------


def serve_script(handler):  # noqa: ANN001, ANN201
    """Tiny server: handler(method, path, query, body, headers) -> (status, payload, response headers)."""

    class H(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def any(self) -> None:
            parsed = urlparse(self.path)
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = (json.loads(raw) if "json" in self.headers.get("Content-Type", "") else raw) if raw else None  # raw bytes: an image upload
            status, payload, extra = handler(self.command, parsed.path, {**{k: v[0] for k, v in parse_qs(parsed.query).items()}, "_raw": parsed.query}, body, self.headers)
            out = json.dumps(payload).encode() if payload is not None else b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(out)))
            for key, value in extra.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_PUT = any  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class JellyfinFake:
    def __init__(self) -> None:
        self.completed = False
        self.user: dict[str, Any] | None = None
        self.password = ""
        self.folders: list[dict[str, Any]] = []
        self.encoding: dict[str, Any] = {"HardwareAccelerationType": "none", "EnableTonemapping": False, "HardwareDecodingCodecs": ["h264"], "Other": 1}
        self.server: dict[str, Any] = {"LibraryMonitorDelay": 60, "LibraryUpdateDuration": 30, "ServerName": "HomeLab", "Other": 1}
        self.display: dict[str, Any] = {"Id": "3ce5b65d", "Client": "emby", "SortBy": "SortName", "CustomPrefs": {"skipForwardLength": "30000"}}
        self.keys: list[dict[str, Any]] = []
        self.livetv: dict[str, Any] = {"PrePaddingSeconds": 0, "PostPaddingSeconds": 0, "EnableRecordingSubfolders": False, "RecordingPath": None}
        self.images: dict[str, bytes] = {}
        self.branding: dict[str, Any] = {"LoginDisclaimer": "", "CustomCss": "", "SplashscreenEnabled": False}
        self.tuners: list[dict[str, Any]] = []
        self.guides: list[dict[str, Any]] = []
        self.others: list[dict[str, Any]] = []  # users made in the Jellyfin UI (not the admin): parental controls apply to them
        self.calls: list[tuple[str, str]] = []

    def add_user(self, name: str, *, admin: bool = False) -> dict[str, Any]:
        user = {"Id": f"u{len(self.others) + 2}", "Name": name, "Configuration": {"SubtitleMode": "Default"},
                "Policy": {"IsAdministrator": admin, "MaxParentalRating": None, "BlockUnratedItems": [], "EnableLiveTvAccess": True, "EnableLiveTvManagement": False,
                           "EnableContentDeletion": True, "EnableContentDownloading": True, "AuthenticationProviderId": "default"}}  # fmt: skip
        self.others.append(user)
        return user

    def everyone(self) -> list[dict[str, Any]]:
        return [self.user, *self.others] if self.user else []

    def __call__(self, method: str, path: str, query: dict[str, str], body: Any, headers: Any) -> tuple[int, Any, dict[str, str]]:
        self.calls.append((method, path))
        if path == "/System/Info/Public":
            return 200, {"StartupWizardCompleted": self.completed}, {}
        if path == "/Startup/Configuration" and method == "POST":
            return 204, None, {}
        if path == "/Startup/User":
            if method == "POST":
                self.user, self.password = {"Id": "u1", "Name": body["Name"], "Configuration": {"PlayDefaultAudioTrack": True, "SubtitleMode": "Default"}}, body["Password"]
            return 200, {"Name": "MyJellyfinUser"}, {}
        if path == "/Startup/RemoteAccess":
            return 204, None, {}
        if path == "/Startup/Complete":
            self.completed = True
            return 204, None, {}
        if path == "/Users/AuthenticateByName":
            if self.user and body["Username"] == self.user["Name"] and body["Pw"] == self.password:
                return 200, {"AccessToken": "tok", "User": self.user}, {}
            return 401, {"error": "bad credentials"}, {}
        if 'Token="tok"' not in (headers.get("Authorization") or ""):
            return 401, {"error": "not signed in"}, {}
        if path == "/Library/VirtualFolders":
            if method == "POST":
                self.folders.append({"Name": query["name"], "CollectionType": query["collectionType"], "Locations": [p["Path"] for p in body["LibraryOptions"]["PathInfos"]]})
                return 204, None, {}
            return 200, self.folders, {}
        if path == "/System/Configuration":
            if method == "POST":
                self.server = body
                return 204, None, {}
            return 200, self.server, {}
        if path == "/System/Restart" and method == "POST":
            return 204, None, {}
        if path == "/System/Configuration/encoding":
            if method == "POST":
                self.encoding = body
                return 204, None, {}
            return 200, self.encoding, {}
        if path == "/Auth/Keys":
            if method == "POST":
                self.keys.append({"AppName": query["app"], "AccessToken": f"key{len(self.keys)}" + "0" * 20})
                return 204, None, {}
            return 200, {"Items": self.keys}, {}
        if path == "/System/Configuration/livetv":
            if method == "POST":
                self.livetv = {k: v for k, v in body.items() if k not in {"TunerHosts", "ListingProviders"}}
                return 204, None, {}
            return 200, {**self.livetv, "TunerHosts": self.tuners, "ListingProviders": self.guides}, {}
        if path == "/System/Configuration/branding":
            if method == "POST":
                self.branding = body
                return 204, None, {}
            return 200, self.branding, {}
        if path == "/UserViews":  # Live TV needs a tuner, Recordings a recording path (as in Jellyfin)
            names = ["Movies", "Shows"] + (["Live TV"] if self.tuners else []) + (["Recordings"] if self.livetv["RecordingPath"] else [])
            return 200, {"Items": [{"Name": n, "Id": n.replace(" ", "").lower()} for n in names]}, {}
        if path.startswith("/Items/") and path.endswith("/Images") and method == "GET":
            item = path.split("/")[2]
            return 200, ([{"ImageType": "Primary", "Size": len(self.images[item])}] if item in self.images else []), {}
        if path.startswith("/Items/") and path.endswith("/Images/Primary") and method == "POST":
            self.images[path.split("/")[2]] = base64.b64decode(body)  # Jellyfin stores the upload as is
            return 204, None, {}
        if path in {"/LiveTv/TunerHosts", "/LiveTv/ListingProviders"} and method == "POST":
            items = self.tuners if path.endswith("TunerHosts") else self.guides
            saved = {**body, "Id": body.get("Id") or f"id{len(items)}"}  # same Id = update in place
            items[:] = [i for i in items if i["Id"] != saved["Id"]] + [saved]
            return 200, saved, {}
        if path == "/DisplayPreferences/usersettings":
            assert self.user and query["userId"] in {u["Id"] for u in self.everyone()} and query["client"] == "emby"
            if method == "POST":
                self.display = body
                return 204, None, {}
            return 200, self.display, {}
        if path == "/Users" and method == "GET":
            return 200, self.everyone(), {}
        if path == "/Users/Configuration" and method == "POST":
            (person,) = [u for u in self.everyone() if u["Id"] == query["userId"]]
            person["Configuration"] = body
            return 204, None, {}
        if path.startswith("/Users/") and path.endswith("/Policy") and method == "POST":
            (person,) = [u for u in self.everyone() if u["Id"] == path.split("/")[2]]
            person["Policy"] = body
            return 204, None, {}
        return 404, {"error": f"no route {method} {path}"}, {}


class SeerrFake:
    def __init__(self, profiles: dict[str, list[str]]) -> None:
        self.profiles = profiles  # app -> quality profile names that exist in Sonarr/Radarr
        self.server_type = 4  # NOT_CONFIGURED
        self.initialized = False
        self.libraries: list[dict[str, Any]] = []
        self.arr: dict[str, list[dict[str, Any]]] = {"radarr": [], "sonarr": []}
        self.logins: list[dict[str, Any]] = []
        self.main: dict[str, Any] = {"apiKey": "seerr-key-123", "defaultPermissions": 32, "blocklistedTags": "", "blocklistedTagsLimit": 50, "hideBlocklisted": False}
        self.keywords = {"erotic movie": 1, "nudity": 2, "gore": 3}  # what TMDB knows (any other name has no exact match)
        self.job: dict[str, Any] = {"id": "process-blocklisted-tags", "cronSchedule": "0 30 1 */7 * *", "running": False}
        self.job_runs = 0
        # age gate: pending requests, and what TMDB says about each title
        self.requests: list[dict[str, Any]] = []
        self.certs: dict[tuple[str, int], tuple[str, list[str]]] = {}  # (type, tmdbId) -> (title, ratings in the US)
        self.blocklist: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, query: dict[str, str], body: Any, headers: Any) -> tuple[int, Any, dict[str, str]]:
        self.calls.append((method, path))
        path = path.removeprefix("/api/v1")
        if path == "/status":
            return 200, {"version": "x"}, {}
        if path == "/settings/public":
            return 200, {"initialized": self.initialized, "mediaServerType": self.server_type}, {}
        if path == "/auth/jellyfin":
            self.logins.append(body)
            if self.server_type != 4 and "hostname" in body:
                return 500, {"error": "Jellyfin hostname already configured"}, {}
            if body["password"] != "pw":
                return 401, {"error": "bad credentials"}, {}
            self.server_type = 2
            return 200, {"id": 1}, {"Set-Cookie": "connect.sid=s%3Aabc; Path=/; HttpOnly"}
        if "connect.sid=s%3Aabc" not in (headers.get("Cookie") or ""):
            return 403, {"message": "cookie 'connect.sid' required"}, {}
        if path == "/settings/jellyfin/library" and method == "GET":
            return 200, self.libraries, {}
        if path == "/settings/jellyfin/library/sync":
            self.libraries = [{"id": f"id-{n}", "name": n, "enabled": False} for n in ("Movies", "Shows")]
            return 200, self.libraries, {}
        if path.startswith("/settings/jellyfin/library/") and method == "PUT":
            (lib,) = [x for x in self.libraries if x["id"] == path.rsplit("/", 1)[1]]
            lib["enabled"] = body["enabled"]
            return 200, lib, {}
        for app in ("radarr", "sonarr"):
            if path == f"/settings/{app}/test":
                return 200, {"profiles": [{"id": i + 10, "name": n} for i, n in enumerate(self.profiles[app])], "rootFolders": []}, {}
            if path == f"/settings/{app}" and method == "GET":
                return 200, self.arr[app], {}
            if path == f"/settings/{app}" and method == "POST":
                if app == "radarr" and "minimumAvailability" not in body:
                    return 400, {"message": "must have required property 'minimumAvailability'"}, {}
                self.arr[app].append({**body, "id": len(self.arr[app])})
                return 201, body, {}
            if path.startswith(f"/settings/{app}/") and method == "PUT":
                self.arr[app][int(path.rsplit("/", 1)[1])] = body
                return 200, body, {}
        if path == "/settings/main":
            if method == "POST":
                self.main.update(body)
            return 200, self.main, {}
        if path == "/auth/me":
            return 200, {"id": 1}, {}
        if path == "/request" and method == "GET":
            return 200, {"results": [r for r in self.requests if r["status"] == 1]}, {}
        if path.startswith("/request/") and method == "POST":
            request_id, action = path.split("/")[2:4]
            (one,) = [r for r in self.requests if r["id"] == int(request_id)]
            one["status"] = {"approve": 2, "decline": 3}[action]
            return 200, one, {}
        if path == "/blocklist":
            self.blocklist.append(body)
            return 201, {}, {}
        if path.startswith(("/movie/", "/tv/")):
            kind, tmdb = path.strip("/").split("/")
            if (kind, int(tmdb)) not in self.certs:
                return 404, {"message": "not found"}, {}
            title, ratings = self.certs[(kind, int(tmdb))]
            if kind == "movie":
                return 200, {"title": title, "releases": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": r} for r in ratings]}, {"iso_3166_1": "DE", "release_dates": [{"certification": "0"}]}]}}, {}
            return 200, {"name": title, "contentRatings": {"results": [{"iso_3166_1": "US", "rating": r} for r in ratings] + [{"iso_3166_1": "DE", "rating": "0"}]}}, {}
        if path == "/search/keyword":
            if "+" in query["_raw"]:  # what the real Seerr answers: its validator wants %20
                return 400, {"message": "Parameter 'query' must be url encoded. Its value may not contain reserved characters."}, {}
            word = query["query"].lower()
            return 200, {"results": [{"id": i, "name": n.title()} for n, i in self.keywords.items() if word in n] + [{"id": 99, "name": word + " party"}]}, {}
        if path == "/settings/jobs":
            return 200, [self.job, {"id": "jellyfin-full-scan", "cronSchedule": "0 0 3 * * *", "running": False}], {}
        if path == "/settings/jobs/process-blocklisted-tags/schedule":
            self.job["cronSchedule"] = body["schedule"]
            return 200, self.job, {}
        if path == "/settings/jobs/process-blocklisted-tags/run":
            self.job_runs += 1
            return 200, self.job, {}
        if path == "/settings/initialize":
            self.initialized = True
            return 200, {"initialized": True}, {}
        return 404, {"error": f"no route {method} {path}"}, {}


LIBRARIES = [{"name": "Movies", "type": "movies", "path": "/data/media/movies"}, {"name": "Shows", "type": "tvshows", "path": "/data/media/tv"}]


TILES_DIR = str(Path(__file__).resolve().parents[3] / "k8s/apps/media/media-stack/files/tiles")
BRANDING_DIR = str(Path(__file__).resolve().parents[3] / "k8s/apps/media/media-stack/files/branding")


def jellyfin_cfg(url: str) -> dict[str, Any]:
    return {
        "url": url, "host": "jellyfin", "port": 8096, "serverName": "HomeLab",
        "libraryUpdate": {"sonarr": ["onDownload", "onRename"], "radarr": ["onDownload", "onMovieDelete"]},
        "tiles": {"Movies": "movies.jpg", "Shows": "shows.jpg", "Live TV": "livetv.jpg", "Recordings": "recordings.jpg"}, "tilesDir": TILES_DIR, "branding": True, "brandingDir": BRANDING_DIR,
         "metadata": {"language": "en", "country": "BG"}, "libraries": LIBRARIES,
        "server": {"LibraryMonitorDelay": 5, "LibraryUpdateDuration": 5, "EnableMetrics": True},
        "landing": {"landing-livetv": "channels"},
        "restrictedUsers": {"adi": {"maxParentalRating": 10}},
        "encoding": {"HardwareAccelerationType": "nvenc", "EnableTonemapping": True, "HardwareDecodingCodecs": ["hevc", "h264"]},
        "userDefaults": {"AudioLanguagePreference": "bul", "SubtitleLanguagePreference": "bul", "SubtitleMode": "Smart"},
        "liveTv": {
            "tuner": {"name": "Bulsatcom", "url": "http://bulsat:8080/playlist.m3u", "options": {"AllowStreamSharing": True, "IgnoreDts": True, "TunerCount": 0}},
            "guide": {"url": "http://bulsat:8080/epg.xml"},
            "recording": {"path": "/recordings", "subfolders": True, "prePaddingSeconds": 60, "postPaddingSeconds": 120},
        },
    }  # fmt: skip


def seerr_cfg(url: str) -> dict[str, Any]:
    return {
        "url": url, "jellyfin": {"host": "jellyfin", "port": 8096, "libraries": LIBRARIES},
        "radarr": {"host": "radarr", "port": 7878, "profile": "HD Bluray + WEB", "rootFolder": "/data/media/movies", "extra": {"minimumAvailability": "released"}},
        "sonarr": {"host": "sonarr", "port": 8989, "profile": "WEB-1080p", "rootFolder": "/data/media/tv", "extra": {"seriesType": "standard"}},
    }  # fmt: skip


@pytest.fixture
def media_servers(world):  # noqa: ANN001, ANN201
    fakes, cfg, _ = world
    return fakes["jellyfin"], fakes["seerr"], cfg["jellyfin"], cfg["seerr"]


ADMIN = ("owner", "pw")
KEYS = {"radarr": "r" * 32, "sonarr": "s" * 32}  # the keys in the `world` fixture


def test_jellyfin_wizard_libraries_nvenc_and_language_defaults_then_nothing_to_do(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    assert arr.jellyfin(cfg, ADMIN) is not None
    assert jelly.completed and jelly.user["Name"] == "owner"
    assert {(f["Name"], f["CollectionType"], tuple(f["Locations"])) for f in jelly.folders} == {("Movies", "movies", ("/data/media/movies",)), ("Shows", "tvshows", ("/data/media/tv",))}
    assert jelly.encoding["HardwareAccelerationType"] == "nvenc" and jelly.encoding["Other"] == 1  # unmanaged settings survive
    assert jelly.display["CustomPrefs"] == {"skipForwardLength": "30000", "landing-livetv": "channels"} and jelly.display["SortBy"] == "SortName"
    assert jelly.server["LibraryMonitorDelay"] == 5 and jelly.server["LibraryUpdateDuration"] == 5 and jelly.server["Other"] == 1
    assert jelly.user["Configuration"]["AudioLanguagePreference"] == "bul" and jelly.user["Configuration"]["SubtitleMode"] == "Smart"
    jelly.calls.clear()
    client = arr.jellyfin(cfg, ADMIN)
    assert client.writes == 0 and [c for c in jelly.calls if c[0] != "GET" and c[1] != "/Users/AuthenticateByName"] == []


def test_jellyfin_is_restarted_once_when_metrics_are_switched_on_and_never_again(media_servers) -> None:  # noqa: ANN001
    """/metrics is mapped when the server starts: the run that flips EnableMetrics restarts Jellyfin at its very end, later runs do not."""
    jelly, _, cfg, _ = media_servers
    client = arr.jellyfin(cfg, ADMIN)
    assert jelly.server["EnableMetrics"] is True and client.restart_pending is True
    assert ("POST", "/System/Restart") not in jelly.calls, "restarting in the middle of the run would break the steps that follow"
    arr.restart_jellyfin(client)
    assert jelly.calls.count(("POST", "/System/Restart")) == 1 and client.restart_pending is False
    arr.restart_jellyfin(client)
    assert jelly.calls.count(("POST", "/System/Restart")) == 1
    jelly.calls.clear()
    again = arr.jellyfin(cfg, ADMIN)
    arr.restart_jellyfin(again)
    assert again.restart_pending is False and ("POST", "/System/Restart") not in jelly.calls  # already on: nothing to restart


def test_jellyfin_live_tv_adds_the_tuner_and_guide_with_the_token_then_nothing_to_do(media_servers, capsys) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN, "tok123")
    (tuner,), (guide,) = jelly.tuners, jelly.guides
    assert (tuner["Type"], tuner["FriendlyName"], tuner["Url"]) == ("m3u", "Bulsatcom", "http://bulsat:8080/playlist.m3u?token=tok123")
    assert tuner["AllowStreamSharing"] is True and tuner["IgnoreDts"] is True
    assert (guide["Type"], guide["Path"], guide["EnableAllTuners"]) == ("xmltv", "http://bulsat:8080/epg.xml?token=tok123", True)
    assert "tok123" not in capsys.readouterr().out, "the token must never be logged"
    jelly.calls.clear()
    client = arr.jellyfin(cfg, ADMIN, "tok123")
    assert client.writes == 0 and [c for c in jelly.calls if c[0] != "GET" and c[1] != "/Users/AuthenticateByName"] == []


def test_jellyfin_live_tv_follows_a_rotated_token_in_place_and_keeps_what_the_owner_changed(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN, "old")
    jelly.guides[0]["ChannelMappings"] = [{"Name": "bTV", "Value": "btv"}]  # edited in the UI
    arr.jellyfin(cfg, ADMIN, "new")
    (tuner,), (guide,) = jelly.tuners, jelly.guides  # updated, not duplicated
    assert tuner["Url"].endswith("?token=new") and guide["Path"].endswith("?token=new")
    assert guide["ChannelMappings"] == [{"Name": "bTV", "Value": "btv"}]


def test_jellyfin_live_tv_is_skipped_without_a_token(media_servers, capsys) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN)
    assert jelly.tuners == [] and jelly.guides == [] and "live tv skipped" in capsys.readouterr().out


def test_sonarr_and_radarr_tell_jellyfin_to_rescan_with_one_api_key_and_converge(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    jelly = arr.jellyfin(cfg["jellyfin"], ADMIN)
    assert arr.jellyfin_notify(cfg, keys, jelly) is not None
    (key,) = fakes["jellyfin"].keys
    assert key["AppName"] == "arr-bootstrap"
    for app, events in (("sonarr", ["onDownload", "onRename"]), ("radarr", ["onDownload", "onMovieDelete"])):
        (note,) = fakes[app].lists["/api/v3/notification"]
        values = arr.field_values(note)
        assert (note["name"], note["implementation"]) == ("Jellyfin", "MediaBrowser")
        assert (values["host"], values["port"], values["apiKey"], values["updateLibrary"], values["notify"]) == ("jellyfin", 8096, key["AccessToken"], True, False)
        assert sorted(e for e, v in note.items() if e.startswith("on") and v is True) == sorted(events)
    before = {n: len(writes(fakes[n])) for n in ("sonarr", "radarr")}
    key_posts = [c for c in fakes["jellyfin"].calls if c == ("POST", "/Auth/Keys")]
    arr.jellyfin_notify(cfg, keys, jelly)
    assert {n: len(writes(fakes[n])) for n in ("sonarr", "radarr")} == before, "a converged run writes nothing"
    assert [c for c in fakes["jellyfin"].calls if c == ("POST", "/Auth/Keys")] == key_posts and len(fakes["jellyfin"].keys) == 1


def test_the_jellyfin_notification_is_repaired_when_someone_turns_library_update_off(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    jelly = arr.jellyfin(cfg["jellyfin"], ADMIN)
    arr.jellyfin_notify(cfg, keys, jelly)
    note = fakes["radarr"].lists["/api/v3/notification"][0]
    note["onDownload"] = False
    arr.jellyfin_notify(cfg, keys, jelly)
    assert fakes["radarr"].lists["/api/v3/notification"][0]["onDownload"] is True


def test_the_jellyfin_notification_is_skipped_until_jellyfin_is_set_up(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    assert arr.jellyfin_notify(cfg, keys, None) is None
    assert fakes["sonarr"].lists["/api/v3/notification"] == []


def test_live_tv_recording_is_configured_once_and_converges(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN, "tok")
    assert (jelly.livetv["RecordingPath"], jelly.livetv["EnableRecordingSubfolders"], jelly.livetv["PrePaddingSeconds"], jelly.livetv["PostPaddingSeconds"]) == ("/recordings", True, 60, 120)
    jelly.calls.clear()
    client = arr.jellyfin(cfg, ADMIN, "tok")
    assert client.writes == 0 and [c for c in jelly.calls if c[0] != "GET" and c[1] != "/Users/AuthenticateByName"] == []


def test_live_tv_recording_is_set_even_without_an_iptv_token(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN)
    assert jelly.livetv["RecordingPath"] == "/recordings" and jelly.tuners == []


def test_home_tiles_are_uploaded_when_their_view_exists_and_only_when_the_file_changed(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN)  # no token: no tuner, so no Live TV tile yet; the recording path creates Recordings
    assert set(jelly.images) == {"movies", "shows", "recordings"}
    arr.jellyfin(cfg, ADMIN, "tok")  # the tuner now exists: the Live TV tile follows
    assert set(jelly.images) == {"movies", "shows", "recordings", "livetv"}
    for name, tile in (("movies", "movies.jpg"), ("shows", "shows.jpg"), ("livetv", "livetv.jpg"), ("recordings", "recordings.jpg")):
        assert jelly.images[name] == (Path(TILES_DIR) / tile).read_bytes()
    jelly.calls.clear()
    client = arr.jellyfin(cfg, ADMIN, "tok")
    assert client.writes == 0 and [c for c in jelly.calls if c[0] == "POST" and "Images" in c[1]] == []
    jelly.images["shows"] = b"somebody replaced it"
    arr.jellyfin(cfg, ADMIN, "tok")
    assert jelly.images["shows"] == (Path(TILES_DIR) / "shows.jpg").read_bytes()


def test_branding_css_carries_the_logo_inline_is_written_once_and_keeps_the_other_branding_fields(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    jelly.branding["LoginDisclaimer"] = "set by the owner"
    arr.jellyfin(cfg, ADMIN)
    css = jelly.branding["CustomCss"]
    logo = base64.b64encode((Path(BRANDING_DIR) / "logo.png").read_bytes()).decode()
    assert f'url("data:image/png;base64,{logo}")' in css and "__LOGO__" not in css
    assert "--jf-palette-primary-main" in css and jelly.branding["LoginDisclaimer"] == "set by the owner"
    jelly.calls.clear()
    assert arr.jellyfin(cfg, ADMIN).writes == 0 and [c for c in jelly.calls if c[0] == "POST" and "branding" in c[1]] == []
    jelly.branding["CustomCss"] = "body { color: red }"  # edited in the UI: the file wins again
    arr.jellyfin(cfg, ADMIN)
    assert jelly.branding["CustomCss"] == css


def test_branding_is_left_alone_when_switched_off(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin({**cfg, "branding": False}, ADMIN)
    assert jelly.branding["CustomCss"] == ""


def test_jellyfin_is_skipped_without_an_admin_account_and_never_overrides_a_users_choice(media_servers, capsys) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    assert arr.jellyfin(cfg, ("", "")) is None and jelly.calls == []
    assert "jellyfin: skipped" in capsys.readouterr().out
    arr.jellyfin(cfg, ADMIN)
    jelly.user["Configuration"].update({"AudioLanguagePreference": "eng", "SubtitleMode": "None"})  # the user chose
    arr.jellyfin(cfg, ADMIN)
    assert jelly.user["Configuration"]["AudioLanguagePreference"] == "eng" and jelly.user["Configuration"]["SubtitleMode"] == "None"


def test_jellyfin_wrong_admin_password_is_an_error_not_a_second_wizard(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN)
    with pytest.raises(arr.ApiError, match="401"):
        arr.jellyfin(cfg, ("owner", "wrong"))


def test_seerr_setup_is_the_first_sign_in_and_connects_the_arrs_with_the_configarr_profiles(media_servers) -> None:  # noqa: ANN001
    _, seerr, _, cfg = media_servers
    client = arr.seerr(cfg, ADMIN, KEYS)
    assert client is not None and seerr.initialized
    assert seerr.logins[0]["hostname"] == "jellyfin" and seerr.logins[0]["serverType"] == 2
    assert all(lib["enabled"] for lib in seerr.libraries) and {lib["name"] for lib in seerr.libraries} == {"Movies", "Shows"}
    (radarr,) = seerr.arr["radarr"]
    assert (radarr["activeProfileName"], radarr["activeProfileId"], radarr["activeDirectory"], radarr["isDefault"]) == ("HD Bluray + WEB", 11, "/data/media/movies", True)
    (sonarr,) = seerr.arr["sonarr"]
    assert (sonarr["activeProfileName"], sonarr["apiKey"], sonarr["seriesType"]) == ("WEB-1080p", "s" * 32, "standard")


def test_seerr_later_runs_sign_in_without_naming_the_server_and_write_nothing(media_servers) -> None:  # noqa: ANN001
    _, seerr, _, cfg = media_servers
    arr.seerr(cfg, ADMIN, KEYS)
    seerr.calls.clear()
    client = arr.seerr(cfg, ADMIN, KEYS)
    assert client.writes == 0
    assert "hostname" not in seerr.logins[-1]  # Seerr answers 500 "already configured" when it is sent again
    assert [c for c in seerr.calls if c[0] in {"PUT", "POST"} and c[1] != "/api/v1/auth/jellyfin" and not c[1].endswith("/test")] == []


def test_seerr_repairs_drift_and_waits_for_a_profile_that_configarr_has_not_created_yet(media_servers, capsys) -> None:  # noqa: ANN001
    _, seerr, _, cfg = media_servers
    seerr.profiles["radarr"] = ["Any"]  # Configarr has not run yet
    assert arr.seerr(cfg, ADMIN, KEYS) is not None
    out = capsys.readouterr().out
    assert "WARN seerr: radarr has no quality profile 'HD Bluray + WEB' yet" in out and seerr.arr["radarr"] == [] and len(seerr.arr["sonarr"]) == 1
    seerr.profiles["radarr"] = ["Any", "HD Bluray + WEB"]
    arr.seerr(cfg, ADMIN, KEYS)
    assert len(seerr.arr["radarr"]) == 1
    seerr.arr["sonarr"][0]["activeDirectory"] = "/elsewhere"  # edited in the UI
    arr.seerr(cfg, ADMIN, KEYS)
    assert seerr.arr["sonarr"][0]["activeDirectory"] == "/data/media/tv"


def test_run_skips_jellyfin_and_seerr_without_credentials_and_still_succeeds(world, monkeypatch, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    for name in ("JELLYFIN_ADMIN_USERNAME", "JELLYFIN_ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert arr.run(cfg, keys) == 0
    out = capsys.readouterr().out
    assert "jellyfin: skipped" in out and "seerr: skipped" in out
    assert fakes["jellyfin"].calls == [] and fakes["seerr"].calls == []


def test_run_with_the_admin_account_sets_up_jellyfin_then_seerr_and_converges(world, monkeypatch) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    assert arr.run(cfg, keys) == 0
    assert fakes["jellyfin"].completed and fakes["seerr"].initialized and len(fakes["seerr"].arr["radarr"]) == 1
    for name in ("jellyfin", "seerr"):
        fakes[name].calls.clear()
    assert arr.run(cfg, keys) == 0
    changes = [c for n in ("jellyfin", "seerr") for c in fakes[n].calls if c[0] != "GET" and "AuthenticateByName" not in c[1] and "/auth/jellyfin" not in c[1] and not c[1].endswith("/test")]
    assert changes == []


def test_a_default_screen_the_user_chose_is_never_overwritten(media_servers) -> None:  # noqa: ANN001
    jelly, _, cfg, _ = media_servers
    arr.jellyfin(cfg, ADMIN)  # first run creates the user
    jelly.display["CustomPrefs"]["landing-livetv"] = "guide"
    jelly.calls.clear()
    client = arr.jellyfin(cfg, ADMIN)
    assert jelly.display["CustomPrefs"]["landing-livetv"] == "guide" and client.writes == 0


def test_cleanuparr_is_set_up_through_its_api_and_later_runs_need_no_login(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fake = fakes["cleanuparr"]
    assert arr.run(cfg, keys) == 0
    assert fake.account == {"username": "admin", "password": arr.cleanuparr_password(keys["prowlarr"])} and fake.completed
    assert len(arr.cleanuparr_password(keys["prowlarr"])) == 64 and arr.cleanuparr_password("other") != arr.cleanuparr_password(keys["prowlarr"])
    assert fake.general["auth"] == {"disableAuthForLocalAddresses": True, "trustForwardedHeaders": False, "trustedNetworks": ["10.244.0.0/16"]}
    assert [i["name"] for i in fake.apps["sonarr"]["instances"]] == ["Sonarr"] and fake.apps["radarr"]["instances"][0]["version"] == 6
    assert [(c["name"], c["typeName"], c["host"]) for c in fake.clients] == [("qBittorrent", "qBittorrent", "http://qbittorrent:8080")]
    assert fake.cleaner["enabled"] and fake.cleaner["downloadingMetadataMaxStrikes"] == 6 and fake.cleaner["errored"]["maxStrikes"] == 3
    assert fake.cleaner["failedImport"]["maxStrikes"] == 6 and fake.cleaner["failedImport"]["ignorePrivate"] is True, "private trackers are never touched"
    (rule,) = fake.stall
    assert (rule["name"], rule["maxStrikes"], rule["privacyType"]) == ("Stalled public torrents", 6, "Public"), "private trackers are never touched"
    assert "cleanuparr: no login from the pod network" in capsys.readouterr().out
    fake.calls.clear()
    logins = fake.logins
    assert arr.run(cfg, keys) == 0
    assert fake.logins == logins and not any(m == "POST" and "login" in p for m, p in fake.calls), "the trusted network is not asked to sign in"
    assert writes(fake) == []


def test_cleanuparr_drift_is_repaired_and_the_owners_other_rules_are_kept(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fake = fakes["cleanuparr"]
    arr.run(cfg, keys)
    fake.cleaner["downloadingMetadataMaxStrikes"] = 0  # someone switched the metadata rule off
    fake.general["dryRun"] = True  # the owner's own setting
    fake.stall[0]["maxStrikes"] = 99
    fake.stall.append({"id": "own", "name": "My rule", "maxStrikes": 3})
    fake.clients[0]["host"] = "http://elsewhere:1"
    fake.apps["sonarr"]["instances"][0]["url"] = "http://old:8989/"
    assert arr.run(cfg, keys) == 0
    assert fake.cleaner["downloadingMetadataMaxStrikes"] == 6 and fake.general["dryRun"] is True
    assert {r["name"]: r["maxStrikes"] for r in fake.stall} == {"Stalled public torrents": 6, "My rule": 3}
    assert fake.clients[0]["host"] == "http://qbittorrent:8080" and fake.apps["sonarr"]["instances"][0]["url"].startswith("http://sonarr:8989")


def test_finished_torrents_are_only_stopped_after_ratio_one_or_a_day(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fake = fakes["cleanuparr"]
    arr.run(cfg, keys)
    assert fake.download_cleaner["enabled"] is True and fake.download_cleaner["cronExpression"] == "0 0 * * * ?"
    (rule,) = fake.seeding
    assert rule["categories"] == ["tv", "movies"] and rule["privacyType"] == "Public" and rule["action"] == "Stop"
    assert (rule["maxRatio"], rule["maxSeedTime"], rule["minSeedTime"]) == (1.0, 24, 0)
    assert rule["deleteSourceFiles"] is False, "the torrent stays in qBittorrent with its files; nothing is deleted"
    assert fake.cleaner["failedImport"] == {"maxStrikes": 6, "ignorePrivate": True, "deletePrivate": False, "patternMode": "Exclude", "patterns": []}
    first = len(writes(fake))
    assert arr.run(cfg, keys) == 0 and len(writes(fake)) == first, "a converged run writes nothing"


def test_malware_blocker_and_blacklist_sync_are_on_and_never_touch_private_torrents(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fake = fakes["cleanuparr"]
    arr.run(cfg, keys)
    blocker = fake.blocker
    assert blocker["enabled"] is True and blocker["cronExpression"] == "0 0/5 * * * ?"
    for app in ("sonarr", "radarr"):
        assert blocker[app] == {"enabled": True, "blocklistType": "Blacklist", "blocklistPath": "https://lists.example/blacklist_permissive"}
    assert blocker["lidarr"]["enabled"] is False, "only the apps of this stack get a blocklist"
    assert (blocker["ignorePrivate"], blocker["deletePrivate"], blocker["processNoContentId"], blocker["deleteIfAnyFileBlocked"]) == (True, False, False, False)
    assert fake.sync == {"enabled": True, "cronExpression": "0 0 * * * ?", "blacklistPath": "https://lists.example/blacklist_permissive"}
    first = len(writes(fake))
    assert arr.run(cfg, keys) == 0 and len(writes(fake)) == first, "a converged run writes nothing"
    fake.blocker["enabled"] = False
    fake.blocker["ignorePrivate"] = False
    fake.sync["enabled"] = False
    assert arr.run(cfg, keys) == 0 and fake.blocker["enabled"] and fake.blocker["ignorePrivate"] and fake.sync["enabled"]


def test_the_child_can_only_watch_up_to_pg_and_never_live_tv_and_the_second_seerr_is_request_only(world, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    fakes, cfg, keys = world
    jelly, adi_seerr = fakes["jellyfin"], fakes["seerr-adi"]
    adi = jelly.others[0]
    adi["Policy"]["EnableLiveTvAccess"] = True
    assert arr.run(cfg, keys) == 0
    policy = adi["Policy"]
    assert policy["MaxParentalRating"] == 10 and policy["BlockUnratedItems"] == arr.JF_UNRATED and "Movie" in policy["BlockUnratedItems"] and "Series" in policy["BlockUnratedItems"]
    assert (policy["EnableLiveTvAccess"], policy["EnableContentDeletion"], policy["EnableContentDownloading"]) == (False, False, False)
    assert policy["AuthenticationProviderId"] == "default" and policy["IsAdministrator"] is False, "the rest of the policy is kept"
    assert adi_seerr.initialized and adi_seerr.main["defaultPermissions"] == 32, "everyone but the admin may only request"
    assert [e["name"] for e in adi_seerr.arr["radarr"]] == ["Radarr"] and [e["name"] for e in adi_seerr.arr["sonarr"]] == ["Sonarr"]
    first = {n: len(writes(f)) for n, f in fakes.items() if hasattr(f, "calls") and n != "jellyfin"}
    jelly.calls.clear()
    assert arr.run(cfg, keys) == 0
    assert [c for c in jelly.calls if c[0] != "GET" and c[1] != "/Users/AuthenticateByName"] == [], "a converged run writes nothing"
    adi_seerr.main["defaultPermissions"] = 2  # someone made new users administrators
    assert arr.run(cfg, keys) == 0 and adi_seerr.main["defaultPermissions"] == 32
    assert first


def test_the_childs_seerr_blocklists_adult_keywords_found_by_name_and_runs_the_job_once(world, monkeypatch, capsys) -> None:  # noqa: ANN001
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    fakes, cfg, keys = world
    child, main = fakes["seerr-adi"], fakes["seerr"]
    assert arr.run(cfg, keys) == 0
    assert child.main["blocklistedTags"] == "1,2,3", "exact name matches only: 'no such keyword' and look-alikes are not blocklisted"
    assert (child.main["blocklistedTagsLimit"], child.main["hideBlocklisted"]) == (25, True)
    assert child.job["cronSchedule"] == "0 30 1 * * *" and child.job_runs == 1
    assert "TMDB has no keyword named 'no such keyword'" in capsys.readouterr().out
    assert main.main["blocklistedTags"] == "" and main.job_runs == 0, "the other Seerr is not affected"
    assert arr.run(cfg, keys) == 0 and child.job_runs == 1, "a converged run does not start the job again"
    cfg["seerrAdi"]["adultFilter"]["keywords"].append("sex")  # a new keyword: saved and blocklisted by a new job run
    child.keywords["sex"] = 4
    assert arr.run(cfg, keys) == 0 and child.main["blocklistedTags"] == "1,2,3,4" and child.job_runs == 2
    child.keywords.clear()
    assert arr.run(cfg, keys) == 1 and child.main["blocklistedTags"] == "1,2,3,4", "nothing found = error, the list is never emptied"


def test_the_childs_seerr_declines_and_blocklists_everything_above_pg_and_leaves_the_rest_for_the_owner(world, monkeypatch, capsys) -> None:  # noqa: ANN001
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    fakes, cfg, keys = world
    child, main = fakes["seerr-adi"], fakes["seerr"]
    assert arr.run(cfg, keys) == 0  # first run: the wizard is completed, nothing is pending yet
    child.certs = {
        ("movie", 10): ("Cars", ["G", "PG"]), ("movie", 11): ("Deadpool", ["R"]), ("movie", 12): ("Unrated", []), ("movie", 13): ("Mixed", ["PG", "PG-13"]),
        ("tv", 20): ("Bluey", ["TV-Y"]), ("tv", 21): ("Dark", ["TV-MA"]),
    }  # fmt: skip
    child.requests = [{"id": i, "status": 1, "type": k, "media": {"tmdbId": t}} for i, (k, t) in enumerate(child.certs, 1)]
    child.requests.append({"id": 99, "status": 1, "type": "movie", "media": {"tmdbId": 404}})  # TMDB cannot be read for this one
    assert arr.run(cfg, keys) == 0
    status = {r["id"]: r["status"] for r in child.requests}
    assert status == {1: 1, 2: 3, 3: 3, 4: 3, 5: 1, 6: 3, 99: 1}, "PG/G/TV-Y stay pending for the owner; R, unrated, any rating above PG, TV-MA are declined; unreadable stays pending"
    assert [(b["title"], b["mediaType"], b["user"]) for b in child.blocklist] == [("Deadpool", "movie", 1), ("Unrated", "movie", 1), ("Mixed", "movie", 1), ("Dark", "tv", 1)]
    out = capsys.readouterr().out
    assert "declined and blocklisted 'Deadpool' (rated R in US" in out and "declined and blocklisted 'Unrated' (rated nothing" in out and "request 99" in out
    assert not any(r["id"] == 99 and r["status"] != 1 for r in child.requests)
    assert arr.run(cfg, keys) == 0 and len(child.blocklist) == 4, "declined requests are not looked at again"
    assert main.requests == [], "the other Seerr is not touched"
    cfg["seerrAdi"]["ageGate"]["approveAllowed"] = True
    assert arr.run(cfg, keys) == 0 and {r["id"]: r["status"] for r in child.requests}[1] == 2 and {r["id"]: r["status"] for r in child.requests}[5] == 2


def test_parental_controls_wait_for_a_user_that_does_not_exist_and_never_touch_an_administrator(world, capsys, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    fakes, cfg, keys = world
    cfg["jellyfin"]["restrictedUsers"] = {"nobody": {"maxParentalRating": 10}}
    assert arr.run(cfg, keys) == 0
    assert "user 'nobody' does not exist yet" in capsys.readouterr().out
    cfg["jellyfin"]["restrictedUsers"] = {"boss": {"maxParentalRating": 10}}
    boss = fakes["jellyfin"].add_user("boss", admin=True)
    assert arr.run(cfg, keys) == 1, "an administrator cannot be restricted: error, nothing written"
    assert boss["Policy"]["MaxParentalRating"] is None


def test_the_seeker_searches_what_is_still_missing_by_itself(world) -> None:  # noqa: ANN001
    """A replacement search Cleanuparr skipped (the release came back after its removal) must not wait for a manual search."""
    fakes, cfg, keys = world
    fake = fakes["cleanuparr"]
    arr.run(cfg, keys)
    assert fake.seeker["proactiveSearchEnabled"] is True and fake.seeker["searchEnabled"] is True and fake.seeker["searchInterval"] == 30
    assert sorted(i["instanceName"] for i in fake.seeker_instances.values()) == ["Radarr", "Sonarr"]
    for i in fake.seeker_instances.values():
        assert (i["enabled"], i["monitoredOnly"], i["activeDownloadLimit"], i["minCycleTimeDays"], i["ignoreStruckDownloads"], i["restUnitsEnabled"], i["restMaxDays"]) == (True, True, 0, 3, True, True, 14)
    first = len(writes(fake))
    assert arr.run(cfg, keys) == 0 and len(writes(fake)) == first, "a converged run writes nothing"
    fake.seeker_instances[next(iter(fake.seeker_instances))]["enabled"] = False  # switched off by hand
    fake.seeker["proactiveSearchEnabled"] = False
    assert arr.run(cfg, keys) == 0 and fake.seeker["proactiveSearchEnabled"] is True and all(i["enabled"] for i in fake.seeker_instances.values())


def test_download_cleaner_drift_is_repaired_and_the_owners_other_rules_and_ignored_downloads_are_kept(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fake = fakes["cleanuparr"]
    arr.run(cfg, keys)
    fake.download_cleaner["enabled"] = False
    fake.download_cleaner["ignoredDownloads"] = ["keep-me"]
    fake.seeding[0]["maxSeedTime"] = 9999
    fake.seeding.append({"id": "own", "name": "Mine", "priority": 2, "categories": ["music"], "maxRatio": 5})
    assert arr.run(cfg, keys) == 0
    assert fake.download_cleaner["enabled"] is True and fake.download_cleaner["ignoredDownloads"] == ["keep-me"]
    assert {r["name"]: r["maxSeedTime"] for r in fake.seeding if r["id"] != "own"} == {"Seed to ratio 1.0 or one day": 24}
    assert [r for r in fake.seeding if r["id"] == "own"][0]["maxRatio"] == 5 and fake.seeding[0]["priority"] == 1


def test_maintainerr_is_connected_to_everything_with_keys_the_cluster_already_has_and_the_second_run_writes_nothing(world, monkeypatch) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    fake = fakes["maintainerr"]
    assert arr.run(cfg, keys) == 0
    assert fake.jellyfin["jellyfin_url"] == "http://jellyfin:8096" and len(fake.jellyfin["jellyfin_api_key"]) > 8
    assert [(a["serverName"], a["url"], a["apiKey"]) for a in fake.arr["radarr"]] == [("Radarr", "http://radarr:7878", keys["radarr"])]
    assert [(a["serverName"], a["url"], a["apiKey"]) for a in fake.arr["sonarr"]] == [("Sonarr", "http://sonarr:8989", keys["sonarr"])]
    assert fake.seerr == {"url": "http://seerr:5055", "api_key": "seerr-key-123"}
    assert (fake.download["download_client_type"], fake.download["download_client_url"], fake.download["download_client_delete_data"], fake.download["download_client_fallback_ratio"]) == ("qbittorrent", "http://qbittorrent:8080", True, 1.0)
    assert fake.download["download_client_password"] == "", "qBittorrent trusts the pod network: no account to store"
    first = [c for c in fake.calls if c[0] != "GET"]
    assert arr.run(cfg, keys) == 0 and [c for c in fake.calls if c[0] != "GET"] == first, "a converged run writes nothing"


def test_the_four_cleanup_rule_groups_collect_first_and_delete_through_the_arrs_after_the_grace_period(world, monkeypatch) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    fake = fakes["maintainerr"]
    arr.run(cfg, keys)
    groups = {g["name"]: g for g in fake.groups}
    assert set(groups) == {"Movies: never watched", "Movies: not watched for a long time", "Shows: never watched", "Shows: not watched for a long time"}
    for name, group in groups.items():
        assert group["collection"]["deleteAfterDays"] == 30, "a match is only collected; it is deleted after the grace period"
        assert group["arrAction"] == 0 and group["isActive"] is True and group["forceSeerr"] is True
        assert group["libraryId"] == ("lib-movies" if name.startswith("Movies") else "lib-shows")
        assert (group["radarrSettingsId"] if name.startswith("Movies") else group["sonarrSettingsId"]) == 1
        assert group["rules"][0]["operator"] is None and all(r["operator"] == 0 for r in group["rules"][1:]), "AND between the conditions"
        assert all(r["firstVal"][0] == 6 for r in group["rules"]), "every condition reads Jellyfin: watch history is the source of truth"
    day = 86400
    never = groups["Movies: never watched"]["rules"]
    assert [(r["firstVal"][1], r["action"], r["customVal"]["value"]) for r in never] == [(0, 5, str(180 * day)), (5, 2, "0")]
    shows = groups["Shows: never watched"]["rules"]
    assert [(r["firstVal"][1], r["action"], r["customVal"]["value"]) for r in shows] == [(17, 2, "0"), (16, 5, str(180 * day))], "a show that still gets episodes is left alone"


def test_maintainerr_rules_are_created_once_and_the_owners_changes_in_its_ui_are_kept(world, monkeypatch) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    monkeypatch.setenv("JELLYFIN_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("JELLYFIN_ADMIN_PASSWORD", "pw")
    fake = fakes["maintainerr"]
    arr.run(cfg, keys)
    fake.groups[0]["isActive"] = False  # the owner switched a rule off
    fake.groups[1]["collection"]["deleteAfterDays"] = 7
    fake.arr["radarr"][0]["url"] = "http://old-radarr:7878"  # connections are repaired, rule groups are not
    assert arr.run(cfg, keys) == 0
    assert fake.groups[0]["isActive"] is False and fake.groups[1]["collection"]["deleteAfterDays"] == 7 and len(fake.groups) == 4
    assert fake.arr["radarr"][0]["url"] == "http://radarr:7878"


def test_a_refused_connection_is_an_error_not_a_silent_success(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fakes["maintainerr"].refuse = "qBittorrent"  # Maintainerr answers 200 with code 0 when its connection test fails
    assert arr.run(cfg, keys) == 1
    err = capsys.readouterr().err
    assert "ERROR maintainerr" in err and "qBittorrent" in err


def test_without_the_jellyfin_admin_maintainerr_still_gets_the_arrs_and_qbittorrent_and_the_rules_wait(world, monkeypatch, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    for name in ("JELLYFIN_ADMIN_USERNAME", "JELLYFIN_ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert arr.run(cfg, keys) == 0
    fake = fakes["maintainerr"]
    assert fake.arr["radarr"] and fake.arr["sonarr"] and fake.download["download_client_type"] == "qbittorrent"
    assert fake.jellyfin["jellyfin_url"] is None and fake.seerr["url"] is None and fake.groups == []
    assert "maintainerr: Jellyfin skipped" in capsys.readouterr().out


def test_cleanuparr_outside_the_trusted_networks_signs_in_with_the_derived_password(world) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    fake = fakes["cleanuparr"]
    arr.run(cfg, keys)
    fake.general["auth"]["disableAuthForLocalAddresses"] = False  # bypass off again: a token is needed
    assert arr.run(cfg, keys) == 0 and fake.logins >= 2
    fake.account = {"username": "admin", "password": "changed-by-hand"}
    fake.general["auth"]["disableAuthForLocalAddresses"] = False
    assert arr.run(cfg, keys) == 1, "a password changed in the UI while the bypass is off is an error, not a second account"
