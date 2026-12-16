"""season-packs (k8s/apps/media/media-stack/files/season_packs.py): grabs multi-season packs that Sonarr refuses by itself.

Release dicts mirror what the live Sonarr 4.0.20 returned for Boston Legal (title, rejections, customFormats, score)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[3] / "k8s/apps/media/media-stack/files/season_packs.py"
spec = importlib.util.spec_from_file_location("season_packs", SCRIPT)
assert spec and spec.loader
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)

CFG = {"dryRun": False, "seriesPerRun": 2, "maxSeasonSearches": 3, "rotationSeconds": 1800, "maxPackGiB": 100, "minFreeGiB": 50, "minSeeders": 3, "minFormatScore": 0,
       "multiSeasonFormat": "Multi-season pack", "multiSeasonScore": -10000}  # fmt: skip
GB = 2**30
SERIES = {"id": 6, "title": "Boston Legal", "tvdbId": 76133, "monitored": True}
MISSING = {1: [11, 12], 2: [21, 22], 3: [31], 4: [41], 5: [51]}
PACK_REJECTIONS = ["Custom Formats Multi-season pack have score -2500 below Series profile minimum 0", "Multi-season releases are not supported",
                   "Unknown is not wanted in profile", "Existing file on disk is of equal or higher preference: WEBDL-720p v1", "Episode wasn't requested: 1x1-17", "Wrong season"]  # fmt: skip


def release(title: str, formats: tuple[str, ...] = (), score: int = 0, seeders: int = 11, size: float = 23, rejections: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {"title": title, "guid": f"g-{title}", "indexerId": 7, "customFormats": [{"name": n} for n in formats], "customFormatScore": score, "seeders": seeders,
            "size": int(size * GB), "rejections": PACK_REJECTIONS if rejections is None else rejections, "quality": {"quality": {"id": 0}}, "languages": [{"id": 28}], **extra}  # fmt: skip


BG_PACK = release("Boston Legal S1-S5 BG Audio s1e1 Bulgarian", ("Bulgarian audio only", "Multi-season pack"), 7500 - 10000)


class FakeSonarr:
    def __init__(self, releases: list[dict[str, Any]], queue: list[dict[str, Any]] | None = None, free: float = 172, manual: list[dict[str, Any]] | None = None) -> None:
        self.releases, self.queue, self.free, self.manual, self.posts, self.searched = releases, queue or [], free, manual or [], [], []

    def get(self, path: str) -> Any:
        if path.startswith("/queue"):
            return {"records": self.queue}
        if path == "/rootfolder":
            return [{"freeSpace": int(self.free * GB)}]
        if path == "/series":
            return [SERIES]
        if path.startswith("/episode"):
            return [{"id": i, "seasonNumber": s, "monitored": True, "hasFile": False, "airDateUtc": "2005-01-01T00:00:00Z"} for s, ids in MISSING.items() for i in ids] + [
                {"id": 99, "seasonNumber": 6, "monitored": True, "hasFile": False, "airDateUtc": "2999-01-01T00:00:00Z"},  # not aired
                {"id": 98, "seasonNumber": 0, "monitored": True, "hasFile": False, "airDateUtc": "2005-01-01T00:00:00Z"},  # special
            ]
        if path.startswith("/release"):
            assert "seasonNumber=" in path, "a search without a season returns unrelated releases (live)"
            self.searched.append(path)
            return self.releases
        if path.startswith("/manualimport"):
            return self.manual
        raise AssertionError(path)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.posts.append((method, path, body))


def test_season_range_reads_the_ranges_sonarr_refuses() -> None:
    assert sp.season_range("Boston Legal S1-S5 BG Audio s1e1 Bulgarian") == {1, 2, 3, 4, 5}
    assert sp.season_range("Boston Legal - Seasons 1-5 COMPLETE - HD") == {1, 2, 3, 4, 5}
    assert sp.season_range("Show.S01-S03.1080p") == {1, 2, 3} and sp.season_range("Show S01 to 3") == {1, 2, 3}
    assert sp.season_range("[SubsPlease] Tensei Shitara Ken Deshita S2 - 12 (1080p)") == set(), "season 2 episode 12, not seasons 2-12"
    assert sp.season_range("Boston Legal S02 COMPLETE German") == set() and sp.season_range("Elementary S03E04") == set()


def test_only_a_pack_of_this_series_is_judged() -> None:
    assert sp.is_the_series(SERIES, BG_PACK)
    assert not sp.is_the_series(SERIES, release("Abbott Boston Legal S01-S03 1080p"))
    assert not sp.is_the_series(SERIES, release("Boston Legal S01-S03", tvdbId=1))


def test_a_bulgarian_pack_with_unknown_quality_passes_but_an_english_one_needs_a_known_quality() -> None:
    key, seasons = sp.judge(BG_PACK, SERIES, MISSING, CFG)  # the P2PBG pack: Sonarr says "Multi-season releases are not supported" + "Unknown is not wanted"
    assert key[0] == 3 and seasons == {1, 2, 3, 4, 5}
    english = release("Boston Legal S01-S03 720p WEB-DL", ("English audio", "Multi-season pack"), 2200 - 10000)
    assert sp.judge(english, SERIES, MISSING, CFG) is None, "tier 3 English with Unknown quality"
    known = release("Boston Legal S01-S03 720p WEB-DL", ("English audio", "Multi-season pack"), 2200 - 10000, rejections=[r for r in PACK_REJECTIONS if "Unknown" not in r])
    assert sp.judge(known, SERIES, MISSING, CFG)[1] == {1, 2, 3}


def test_every_other_sonarr_rule_still_holds() -> None:
    for bad in (
        release(BG_PACK["title"], ("Bulgarian audio only", "Multi-season pack"), -2500, rejections=PACK_REJECTIONS + ["Release is blocklisted"]),
        release(BG_PACK["title"], ("Bulgarian audio only", "Multi-season pack"), -2500, rejections=PACK_REJECTIONS + ["Not enough seeders: 0. Minimum seeders: 5"]),
        release(BG_PACK["title"], ("Bulgarian audio only", "Multi-season pack"), -2500, seeders=1),
        release(BG_PACK["title"], ("Bulgarian audio only", "Multi-season pack"), -2500, size=150),
        release(BG_PACK["title"], ("Bulgarian audio only", "Multi-season pack", "LQ"), -2500 - 10000),  # an unwanted format still blocks
        release("Boston Legal S01-S02 German", ("Foreign audio only", "Multi-season pack"), -20000, rejections=["Custom Formats Foreign audio only have score -10000 below Series profile minimum 0"]),
    ):
        assert sp.judge(bad, SERIES, MISSING, CFG) is None, bad["title"]
    only_one_missing_season = {1: [11]}
    assert sp.judge(BG_PACK, SERIES, only_one_missing_season, CFG) is None, "a pack that brings one missing season is Sonarr's job"


def test_the_best_tier_wins_then_the_most_seasons_then_the_seeders() -> None:
    dual = release("Boston Legal S01-S05 DUALAUDiO 1080p", ("Dual Audio tag + BG", "Multi-season pack"), 5000 - 10000, seeders=500)
    english = release("Boston Legal S01-S05 1080p", ("English audio", "Multi-season pack"), 2200 - 10000, seeders=900, rejections=PACK_REJECTIONS[:2])
    sonarr = FakeSonarr([english, dual, BG_PACK])
    assert sp.run(sonarr, CFG) == 0
    ((method, path, body),) = sonarr.posts
    assert (method, path) == ("POST", "/release") and body["guid"] == BG_PACK["guid"], "Bulgarian only beats dual and English whatever the seeders"
    assert body["shouldOverride"] and body["seriesId"] == 6 and body["releaseType"] == "seasonPack"
    assert sorted(body["episodeIds"]) == [11, 12, 21, 22, 31, 41, 51], "the missing aired episodes of the covered seasons, no special, no unaired"


def test_a_three_season_pack_leaves_the_rest_to_sonarrs_own_search() -> None:
    pack = release("Boston Legal S01-S03 1080p", ("Bulgarian audio only", "Multi-season pack"), 7500 - 10000, rejections=PACK_REJECTIONS[:2])
    sonarr = FakeSonarr([pack])
    sp.run(sonarr, CFG)
    assert sorted(sonarr.posts[0][2]["episodeIds"]) == [11, 12, 21, 22, 31], "seasons 4 and 5 stay missing for the Seeker / single episodes / other packs"


def test_dry_run_free_space_and_a_pack_already_queued_grab_nothing() -> None:
    sonarr = FakeSonarr([BG_PACK])
    sp.run(sonarr, {**CFG, "dryRun": True})
    assert sonarr.posts == []
    sonarr = FakeSonarr([BG_PACK], free=60)  # 60 - 23 < the 50 GB floor
    sp.run(sonarr, CFG)
    assert sonarr.posts == []
    # the queue title is the TORRENT name ("Boston Legal"), live: the P2PBG pack was in the queue under that name and a second pack (DAVENET,
    # 34.6 GB) was grabbed 26 minutes later. The episodes it holds are what counts.
    queue = [{"seriesId": 6, "title": "Boston Legal", "status": "downloading", "episodeId": i} for ids in MISSING.values() for i in ids]
    sonarr = FakeSonarr([BG_PACK], queue=queue)
    sp.run(sonarr, CFG)
    assert sonarr.posts == [] and sonarr.searched == [], "nothing missing that is not downloading already: no search either"
    sonarr = FakeSonarr([BG_PACK], queue=queue[:3])  # a pack that holds only some of the episodes: the rest is still wanted
    sp.run(sonarr, CFG)
    assert sorted(sonarr.posts[0][2]["episodeIds"]) == [22, 31, 41, 51], "11, 12 and 21 are downloading already"


def test_a_finished_pack_that_sonarr_left_unimported_is_imported_by_episode() -> None:
    def record(season: int, episode: int, **extra: Any) -> dict[str, Any]:
        return {"title": "Boston Legal", "status": "completed", "trackedDownloadState": "importBlocked", "downloadId": "ABC", "seriesId": 6, "episodeId": season * 10 + episode,
                "episode": {"seasonNumber": season}, **extra}  # fmt: skip

    item = [record(1, 1), record(2, 1), record(3, 1)]  # the same download, three seasons: a pack (the queue title is the torrent name, no season range)
    files = [
        {"path": "/data/torrents/tv/S1/e01.mkv", "episodes": [{"id": 11}], "quality": {"q": 1}, "languages": [{"id": 28}], "rejections": []},
        {"path": "/data/torrents/tv/S2/e01.mkv", "episodes": [{"id": 21}], "quality": {"q": 1}, "languages": [{"id": 28}], "rejections": [{"reason": "Episode wasn't requested"}]},
        {"path": "/data/torrents/tv/S1/sample.mkv", "episodes": [{"id": 12}], "quality": {}, "languages": [], "rejections": [{"reason": "Sample"}]},
        {"path": "/data/torrents/tv/S1/already.mkv", "episodes": [{"id": 13}], "episodeFileId": 5, "quality": {}, "languages": [], "rejections": []},
        {"path": "/data/torrents/tv/extras.mkv", "episodes": [], "quality": {}, "languages": [], "rejections": []},
    ]  # fmt: skip
    sonarr = FakeSonarr([], queue=item, manual=files)
    sp.import_downloaded(sonarr, CFG)
    ((method, path, body),) = sonarr.posts
    assert (method, path, body["name"]) == ("POST", "/command", "ManualImport")
    assert [f["path"] for f in body["files"]] == ["/data/torrents/tv/S1/e01.mkv", "/data/torrents/tv/S2/e01.mkv"]
    assert body["files"][0]["downloadId"] == "ABC" and body["files"][1]["episodeIds"] == [21]
    sonarr = FakeSonarr([], queue=[{**r, "trackedDownloadState": "downloading", "status": "downloading"} for r in item], manual=files)
    sp.import_downloaded(sonarr, CFG)
    assert sonarr.posts == [], "still downloading"
    sonarr = FakeSonarr([], queue=[record(2, 1), record(2, 2)], manual=files)
    sp.import_downloaded(sonarr, CFG)
    assert sonarr.posts == [], "one season is Sonarr's own to import"


def test_the_seasons_searched_are_spread_over_the_missing_ones_and_results_are_merged() -> None:
    assert sp.spread([1, 2, 3], 3) == [1, 2, 3] and sp.spread([1, 2, 3, 4, 5], 3) == [1, 3, 5] and sp.spread([1, 2, 3, 4, 5, 6, 7], 3) == [1, 4, 7]
    sonarr = FakeSonarr([BG_PACK])
    sp.run(sonarr, CFG)
    assert [p.split("seasonNumber=")[1] for p in sonarr.searched] == ["1", "3", "5"]
    assert len(sonarr.posts) == 1, "the same pack found by three searches is grabbed once"
