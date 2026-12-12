"""arr-bootstrap (k8s/apps/media/media-stack/files/arr_bootstrap.py) against an in-process fake of the Servarr/qBittorrent APIs.

The real APIs were exercised with the pinned images (docs/media-architecture.md); this pins the behaviour that matters in CI:
a first run creates everything, a second run writes NOTHING, drift is repaired, masked secrets are not compared, a failing
target does not stop the others.
"""

from __future__ import annotations

import importlib.util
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
        {"definitionName": "eztv", "name": "EZTV", "fields": [], "presets": [], "tags": []},
        {"definitionName": "yts", "name": "YTS", "fields": [], "presets": [], "tags": []},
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


@pytest.fixture
def world():
    fakes = {"qb": qb_fake(), "sonarr": servarr_fake("tvCategory"), "radarr": servarr_fake("movieCategory"), "prowlarr": prowlarr_fake(), "bazarr": bazarr_fake()}
    servers = {name: serve(fake) for name, fake in fakes.items()}
    url = {name: f"http://127.0.0.1:{s.server_address[1]}" for name, s in servers.items()}
    cfg = {
        "qbittorrent": {"url": url["qb"], "preferences": {"save_path": "/data/torrents", "auto_tmm_enabled": True}, "categories": {"tv": "/data/torrents/tv", "movies": "/data/torrents/movies"}},
        "sonarr": {"url": url["sonarr"], "rootFolders": ["/data/media/tv"], "mediaManagement": {"copyUsingHardlinks": True, "deleteEmptyFolders": True}, "completedDownloadHandling": {"enableCompletedDownloadHandling": True}, "downloadClient": {"name": "qBittorrent", "host": "qbittorrent", "port": 8080, "categoryField": "tvCategory", "category": "tv", "removeCompleted": False}},
        "radarr": {"url": url["radarr"], "rootFolders": ["/data/media/movies"], "mediaManagement": {"copyUsingHardlinks": True, "deleteEmptyFolders": True}, "completedDownloadHandling": {"enableCompletedDownloadHandling": True}, "downloadClient": {"name": "qBittorrent", "host": "qbittorrent", "port": 8080, "categoryField": "movieCategory", "category": "movies", "removeCompleted": False}},
        "prowlarr": {"url": url["prowlarr"], "selfUrl": "http://prowlarr:9696", "flaresolverr": {"tag": "flaresolverr", "url": "http://flaresolverr:8191/", "timeout": 60}, "applications": [{"name": "Sonarr", "url": "http://sonarr:8989"}, {"name": "Radarr", "url": "http://radarr:7878"}], "indexers": [{"definition": "eztv", "flaresolverr": True}, {"definition": "yts", "flaresolverr": False}]},
        "bazarr": {"url": url["bazarr"], "languages": ["en", "bg"], "profileId": 1, "profileName": "English + Bulgarian", "providers": ["podnapisi", "subssabbz"], "general": {"minimum_score": 80, "use_embedded_subs": True}, "sonarr": {"host": "sonarr", "port": 8989}, "radarr": {"host": "radarr", "port": 7878}},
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


def test_bazarr_gets_both_languages_a_default_profile_and_the_arr_connections(world, capsys) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    assert arr.run(cfg, keys) == 0
    bazarr = fakes["bazarr"]
    assert sorted(lang["code2"] for lang in bazarr.languages if lang["enabled"]) == ["bg", "en"]  # the stray "de" is switched off
    (profile,) = bazarr.profiles
    assert [i["language"] for i in profile["items"]] == ["en", "bg"] and profile["name"] == "English + Bulgarian"
    general = bazarr.settings["general"]
    # every NEW series and movie gets the profile, i.e. subtitles in both languages without touching anything
    assert general["serie_default_enabled"] is True and general["serie_default_profile"] == 1
    assert general["movie_default_enabled"] is True and general["movie_default_profile"] == 1
    assert general["enabled_providers"] == ["podnapisi", "subssabbz"] and general["minimum_score"] == 80
    assert bazarr.settings["sonarr"] == {"ip": "sonarr", "port": 8989, "apikey": "s" * 32, "base_url": "", "ssl": False}
    assert bazarr.settings["radarr"]["apikey"] == "r" * 32
    assert "opensubtitlescom" not in bazarr.settings and "opensubtitles.com not enabled" in capsys.readouterr().out


def test_opensubtitles_is_enabled_only_when_its_credentials_exist(world, monkeypatch) -> None:  # noqa: ANN001
    fakes, cfg, keys = world
    monkeypatch.setenv("OPENSUBTITLES_USERNAME", "alice")
    monkeypatch.setenv("OPENSUBTITLES_PASSWORD", "pw")
    assert arr.run(cfg, keys) == 0
    bazarr = fakes["bazarr"]
    assert bazarr.settings["general"]["enabled_providers"] == ["podnapisi", "subssabbz", "opensubtitlescom"]
    assert bazarr.settings["opensubtitlescom"]["username"] == "alice"
    bazarr.calls.clear()
    assert arr.run(cfg, keys) == 0 and writes(bazarr) == []


def prowlarr_with_p2pbg(cfg: dict[str, Any]) -> None:
    cfg["prowlarr"]["indexers"].append({"definition": "p2pbg", "flaresolverr": False, "priority": 10, "credentials": {"username": "P2PBG_USERNAME", "password": "P2PBG_PASSWORD"}})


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
