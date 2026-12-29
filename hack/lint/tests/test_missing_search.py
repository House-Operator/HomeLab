"""missing-search (k8s/apps/media/media-stack/files/missing_search.py): the hourly search for missing episodes and movies."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[3] / "k8s/apps/media/media-stack/files/missing_search.py"
spec = importlib.util.spec_from_file_location("missing_search", SCRIPT)
assert spec and spec.loader
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
CFG = {"dryRun": False, "perRun": 2, "minHoursBetween": 24}


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeArr:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.records, self.posts = records, []

    def get(self, path: str) -> Any:
        assert path.startswith("/wanted/missing") and "monitored=true" in path
        return {"records": self.records}

    def post(self, path: str, body: Any) -> None:
        self.posts.append((path, body))


def test_never_searched_first_then_the_longest_ago_and_recent_ones_are_skipped() -> None:
    items = [{"id": 1, "lastSearchTime": ago(30)}, {"id": 2, "lastSearchTime": ago(2)}, {"id": 3}, {"id": 4, "lastSearchTime": ago(100)}]
    assert [i["id"] for i in ms.pick(items, 10, 24, NOW)] == [3, 4, 1]
    assert [i["id"] for i in ms.pick(items, 2, 24, NOW)] == [3, 4], "capped to perRun"


def test_sonarr_gets_one_episode_search_for_the_chosen_episodes() -> None:
    sonarr = FakeArr([{"id": 10, "monitored": True, "seasonNumber": 3, "episodeNumber": 1, "series": {"title": "Elementary"}},
                      {"id": 11, "monitored": True, "lastSearchTime": ago(1)},
                      {"id": 12, "monitored": False},
                      {"id": 13, "monitored": True, "lastSearchTime": ago(50)}])  # fmt: skip
    assert ms.search_episodes(sonarr, CFG, NOW) == 2
    assert sonarr.posts == [("/command", {"name": "EpisodeSearch", "episodeIds": [10, 13]})]


def test_radarr_skips_unreleased_movies() -> None:
    radarr = FakeArr([{"id": 1, "monitored": True, "isAvailable": False, "title": "Not out yet"},
                      {"id": 2, "monitored": True, "isAvailable": True, "title": "Thriller", "year": 1983}])  # fmt: skip
    assert ms.search_movies(radarr, CFG, NOW) == 1
    assert radarr.posts == [("/command", {"name": "MoviesSearch", "movieIds": [2]})]


def test_dry_run_searches_nothing_and_nothing_due_posts_nothing() -> None:
    sonarr = FakeArr([{"id": 10, "monitored": True}])
    ms.search_episodes(sonarr, {**CFG, "dryRun": True}, NOW)
    assert sonarr.posts == []
    none_due = FakeArr([{"id": 10, "monitored": True, "lastSearchTime": ago(1)}])
    ms.search_episodes(none_due, CFG, NOW)
    assert none_due.posts == []


def test_one_app_being_down_does_not_stop_the_other() -> None:
    class Down(FakeArr):
        def get(self, path: str) -> Any:
            raise RuntimeError("connection refused")

    radarr = FakeArr([{"id": 2, "monitored": True, "isAvailable": True}])
    assert ms.run(Down([]), radarr, CFG, NOW) == 1, "exit code 1 so the failed job shows up"
    assert radarr.posts == [("/command", {"name": "MoviesSearch", "movieIds": [2]})]
