#!/usr/bin/env python3
"""Searches for missing items, run hourly by the `missing-search` CronJob (stdlib only, stateless, safe to run any time).

Sonarr and Radarr search once when an item is added and then only look at RSS feeds (Sonarr 15 min, Radarr 30 min), which show NEW uploads
only. An episode or movie nobody uploaded at the right time is therefore never searched again. This job does what "Search All Missing" does,
but spread out so the ~60 indexers are not hammered:

  * Sonarr: monitored, aired, missing episodes (`GET /wanted/missing`) -> command EpisodeSearch
  * Radarr: monitored, missing movies that are released (`isAvailable`) -> command MoviesSearch
  * the items searched LONGEST AGO go first (never searched = first); an item searched within `minHoursBetween` is skipped, so with
    `perRun` items an hour every item is tried about once per `minHoursBetween` and the indexers see a trickle, not a burst
  * Sonarr/Radarr write `lastSearchTime` on every search (this job's and their own), which is the only state used
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def log(message: str) -> None:
    print(message, flush=True)


class Arr:
    def __init__(self, base: str, key: str, timeout: int = 120) -> None:
        self.base, self.key, self.timeout = base.rstrip("/"), key, timeout

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{self.base}/api/v3{path}", data=data, method=method, headers={"X-Api-Key": self.key, "Content-Type": "application/json"})  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path}: HTTP {error.code} {error.read()[:300].decode(errors='replace')}") from error
        return json.loads(raw) if raw else None

    def get(self, path: str) -> Any:
        return self.call("GET", path)

    def post(self, path: str, body: Any) -> Any:
        return self.call("POST", path, body)


def parse_time(value: str | None) -> datetime:
    """`lastSearchTime` of an item; never searched (absent/null) sorts before everything."""
    if not value:
        return EPOCH
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def pick(items: list[dict[str, Any]], per_run: int, min_hours: float, now: datetime) -> list[dict[str, Any]]:
    """The `per_run` least recently searched items, leaving out those searched within `min_hours`."""
    due = [i for i in items if parse_time(i.get("lastSearchTime")) <= now - timedelta(hours=min_hours)]
    return sorted(due, key=lambda i: (parse_time(i.get("lastSearchTime")), i["id"]))[:per_run]


def missing(arr: Arr) -> list[dict[str, Any]]:
    return arr.get("/wanted/missing?page=1&pageSize=1000&monitored=true&includeSeries=true").get("records", [])


def search_episodes(sonarr: Arr, cfg: dict[str, Any], now: datetime) -> int:
    items = [e for e in missing(sonarr) if e.get("monitored")]
    chosen = pick(items, cfg["perRun"], cfg["minHoursBetween"], now)
    log(f"sonarr: {len(items)} missing episodes, {len(chosen)} due")
    for e in chosen:
        series = (e.get("series") or {}).get("title", f"series {e.get('seriesId')}")
        log(f"  {series} S{e.get('seasonNumber', 0):02d}E{e.get('episodeNumber', 0):02d} (last search: {e.get('lastSearchTime') or 'never'})")
    if chosen and not cfg["dryRun"]:
        sonarr.post("/command", {"name": "EpisodeSearch", "episodeIds": [e["id"] for e in chosen]})
    return len(chosen)


def search_movies(radarr: Arr, cfg: dict[str, Any], now: datetime) -> int:
    items = [m for m in missing(radarr) if m.get("monitored") and m.get("isAvailable")]  # not released yet = nothing to find
    chosen = pick(items, cfg["perRun"], cfg["minHoursBetween"], now)
    log(f"radarr: {len(items)} missing released movies, {len(chosen)} due")
    for m in chosen:
        log(f"  {m.get('title')} ({m.get('year')}) (last search: {m.get('lastSearchTime') or 'never'})")
    if chosen and not cfg["dryRun"]:
        radarr.post("/command", {"name": "MoviesSearch", "movieIds": [m["id"] for m in chosen]})
    return len(chosen)


def run(sonarr: Arr, radarr: Arr, cfg: dict[str, Any], now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    failed = 0
    for name, step, arr in (("sonarr", search_episodes, sonarr), ("radarr", search_movies, radarr)):
        try:
            step(arr, cfg, now)
        except Exception as error:  # noqa: BLE001 - one app being down must not stop the other
            log(f"{name}: {error}")
            failed += 1
    return 1 if failed else 0


def main() -> int:
    with open(os.environ.get("MISSING_SEARCH_CONFIG", "/scripts/missing-search.json")) as handle:
        cfg = json.load(handle)
    return run(Arr(cfg["sonarrUrl"], os.environ["SONARR_API_KEY"]), Arr(cfg["radarrUrl"], os.environ["RADARR_API_KEY"]), cfg)


if __name__ == "__main__":
    sys.exit(main())
