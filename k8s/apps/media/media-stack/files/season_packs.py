#!/usr/bin/env python3
"""Multi-season packs for Sonarr, run by the `season-packs` CronJob (stdlib only, stateless, safe to run any time).

Sonarr itself refuses a release that holds several seasons ("Multi-season releases are not supported"), so a series whose only good source is
"Series S01-S03" (or the Bulgarian "S1-S5" pack) is never grabbed. This job does what Sonarr's interactive search does with "override and grab":

  1. for a series with missing, aired, monitored episodes in 2+ seasons it reads Sonarr's own release list (`GET /release?seriesId=&seasonNumber=`, a few seasons spread over the missing ones),
  2. keeps the releases that cover 2+ of those seasons and that Sonarr rejected ONLY for being a pack / not the requested episode / unknown
     quality (every other rule still holds: blocklist, seeders, size, foreign audio and all negative custom-format scores),
  3. picks the best by language tier (Bulgarian only > dual > English > original), then by seasons covered, then by seeders,
  4. grabs it through Sonarr (`POST /release`, shouldOverride) for exactly the missing episodes, so it is a normal tracked download in the `tv`
     category that Cleanuparr watches (a dead pack is removed, blocklisted, and the next candidate is taken on the next run),
  5. when the pack is downloaded and Sonarr leaves it unimported, imports every file by its own episode number (`ManualImport`).

Seasons the pack does not cover are left to Sonarr's own season/episode searches, so "S01-S03 as a pack, S04-S07 as episodes or other packs"
needs nothing more. `dryRun` (default on in values.yaml until the first real grab was checked) only logs what it would do.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

SEASON_RANGE = re.compile(r"(?i)\bS(?:eason)?s?[ ._]?(\d{1,2})(?P<sep>[ ._]?(?:-|–|to|&|\+|thru)[ ._]?)(?P<pre>S(?:eason)?s?[ ._]?)?(\d{1,2})\b")
# Rejections that only say "this is a pack / not what was asked for"; anything else (blocklist, seeders, size, foreign audio ...) stays a no.
PACK_REJECTIONS = (
    "Multi-season releases are not supported",
    "Wrong season",
    "Episode wasn't requested",
    "Unknown Series",
    "Existing file on disk",
    "Custom Formats ",  # judged separately: the score minus the Multi-season format must still reach the profile minimum
)
UNKNOWN_QUALITY = "Unknown is not wanted in profile"
TIERS = {"Bulgarian audio only": 3, "Dual Audio EN+BG": 2, "Dual Audio tag + BG": 2, "English audio": 1}


def log(message: str) -> None:
    print(message, flush=True)


class Sonarr:
    def __init__(self, base: str, key: str, timeout: int = 600) -> None:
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


def season_range(title: str) -> set[int]:
    """The seasons a release title says it holds ("S01-S03", "Seasons 1-5", "S01 to 5"); empty when it names none or only one."""
    found = SEASON_RANGE.search(title)
    if not found:
        return set()
    if not found["pre"] and "-" in found["sep"] and " " in found["sep"]:  # "S2 - 12" is season 2, episode 12 (anime naming), not seasons 2-12
        return set()
    first, last = int(found.group(1)), int(found.group(4))
    return set(range(first, last + 1)) if 0 < first < last <= 60 else set()


def tier_of(release: dict[str, Any]) -> int:
    return max((TIERS.get(f["name"], 0) for f in release.get("customFormats", [])), default=0)


def is_the_series(series: dict[str, Any], release: dict[str, Any]) -> bool:
    """The release title starts with the series title followed by a season marker ("Abbott Elementary S01-S03" is not "Elementary"), and
    when Sonarr matched a series itself it is this one. Needed because the override grab takes the series on trust."""
    if release.get("tvdbId") and release["tvdbId"] != series.get("tvdbId"):
        return False
    words = re.findall(r"[A-Za-z0-9]+", series["title"])
    pattern = r"(?i)^[\W_]*" + r"[\W_]+".join(map(re.escape, words)) + r"(?:[\W_]+(?:19|20)\d\d)?[\W_]+(?:S\d|Season|Complete)"
    return bool(words) and re.match(pattern, release["title"]) is not None


def judge(release: dict[str, Any], series: dict[str, Any], missing: dict[int, list[int]], cfg: dict[str, Any]) -> tuple[tuple[int, int, int], set[int]] | None:
    """(sort key, seasons it brings) when the release is a pack worth grabbing, else None."""
    wanted = season_range(release["title"]) & set(missing)
    if len(wanted) < 2 or not is_the_series(series, release):
        return None
    tier = tier_of(release)
    for reason in release.get("rejections", []):
        if reason == UNKNOWN_QUALITY and tier >= 2:  # SD / unlabelled is the bare minimum for Bulgarian-only and dual releases
            continue
        if not reason.startswith(PACK_REJECTIONS):
            return None
    score = release.get("customFormatScore", 0) - sum(cfg["multiSeasonScore"] for f in release.get("customFormats", []) if f["name"] == cfg["multiSeasonFormat"])
    if score < cfg["minFormatScore"] or release.get("seeders", 0) < cfg["minSeeders"] or release.get("size", 0) > cfg["maxPackGiB"] * 2**30:
        return None
    return (tier, len(wanted), release.get("seeders", 0)), wanted


def missing_episodes(sonarr: Sonarr, series_id: int, queued: frozenset[int] | set[int] = frozenset()) -> dict[int, list[int]]:
    """season -> ids of the monitored, aired episodes that have no file and are not in Sonarr's download queue already."""
    now = datetime.now(UTC).isoformat()
    out: dict[int, list[int]] = {}
    for e in sonarr.get(f"/episode?seriesId={series_id}"):
        if e["seasonNumber"] > 0 and e.get("monitored") and not e.get("hasFile") and e["id"] not in queued and e.get("airDateUtc") and e["airDateUtc"] <= now:
            out.setdefault(e["seasonNumber"], []).append(e["id"])
    return out


def grab(sonarr: Sonarr, series: dict[str, Any], release: dict[str, Any], seasons: set[int], missing: dict[int, list[int]], cfg: dict[str, Any]) -> None:
    ids = [i for s in sorted(seasons) for i in missing[s]]
    what = f"{series['title']}: '{release['title']}' ({release['size'] / 2**30:.1f} GB, {release['seeders']} seeders) for seasons {sorted(seasons)}, {len(ids)} episodes"
    if cfg["dryRun"]:
        log(f"season-packs: DRY RUN, would grab {what}")
        return
    sonarr.call("POST", "/release", {
        "guid": release["guid"], "indexerId": release["indexerId"], "shouldOverride": True, "seriesId": series["id"], "episodeIds": ids,
        "quality": release["quality"], "languages": release["languages"], "releaseType": "seasonPack",
    })  # fmt: skip
    log(f"season-packs: grabbed {what}")


def import_downloaded(sonarr: Sonarr, cfg: dict[str, Any]) -> None:
    """A pack that finished but sits unimported in the queue: import every file by its own episode number."""
    # the queue title is the torrent's own name ("Boston Legal"), not the release title: a pack is a download whose queue records span 2+ seasons
    downloads: dict[str, list[dict[str, Any]]] = {}
    for record in sonarr.get("/queue?pageSize=1000&includeEpisode=true")["records"]:
        if record.get("status") == "completed" and record.get("trackedDownloadState") in ("importBlocked", "importPending", "importFailed"):
            downloads.setdefault(record["downloadId"], []).append(record)
    for records in downloads.values():
        if len({r["episode"]["seasonNumber"] for r in records if r.get("episode")}) < 2:
            continue
        item = records[0]
        files = []
        for f in sonarr.get(f"/manualimport?downloadId={item['downloadId']}&seriesId={item['seriesId']}&filterExistingFiles=true"):
            episodes = [e["id"] for e in f.get("episodes", [])]
            if not episodes or f.get("episodeFileId"):
                continue
            if any("sample" in r.get("reason", "").lower() or "parse" in r.get("reason", "").lower() for r in f.get("rejections", [])):
                continue
            files.append({"path": f["path"], "seriesId": item["seriesId"], "episodeIds": episodes, "quality": f["quality"], "languages": f["languages"],
                          "releaseGroup": f.get("releaseGroup", ""), "downloadId": item["downloadId"], "indexerFlags": 0, "releaseType": "seasonPack"})  # fmt: skip
        if not files:
            continue
        if cfg["dryRun"]:
            log(f"season-packs: DRY RUN, would import {len(files)} files of '{item['title']}'")
            continue
        sonarr.call("POST", "/command", {"name": "ManualImport", "files": files, "importMode": "auto"})
        log(f"season-packs: importing {len(files)} files of '{item['title']}'")


def spread(seasons: list[int], limit: int) -> list[int]:
    """At most `limit` of the seasons, evenly spread from the first to the last (each one is a full indexer search)."""
    if len(seasons) <= limit:
        return seasons
    return [seasons[round(i * (len(seasons) - 1) / (limit - 1))] for i in range(limit)] if limit > 1 else seasons[:1]


def run(sonarr: Sonarr, cfg: dict[str, Any], now: float | None = None) -> int:
    import_downloaded(sonarr, cfg)
    free = min(r["freeSpace"] for r in sonarr.get("/rootfolder"))
    queued = {r["episodeId"] for r in sonarr.get("/queue?pageSize=1000")["records"] if r.get("episodeId")}  # whatever is downloading: a pack, an episode
    todo = []
    for series in sonarr.get("/series"):
        if series.get("monitored"):
            missing = missing_episodes(sonarr, series["id"], queued)
            if len(missing) >= 2:
                todo.append((series, missing))
    if not todo:
        log("season-packs: no series with missing episodes in 2+ seasons")
        return 0
    todo.sort(key=lambda t: t[0]["id"])
    start = int((now if now is not None else time.time()) // cfg["rotationSeconds"]) % len(todo)  # a different series each run
    for series, missing in (todo[(start + i) % len(todo)] for i in range(min(cfg["seriesPerRun"], len(todo)))):
        found = {}
        for season in spread(sorted(missing), cfg["maxSeasonSearches"]):  # a search WITHOUT a season returns unrelated releases; with one, the packs of the series show up
            for r in sonarr.get(f"/release?seriesId={series['id']}&seasonNumber={season}"):
                found.setdefault((r["guid"], r["indexerId"]), r)
        candidates = [(j[0], j[1], r) for r in found.values() if (j := judge(r, series, missing, cfg))]
        fits = [c for c in candidates if free - c[2]["size"] >= cfg["minFreeGiB"] * 2**30]
        if not fits:
            log(f"season-packs: {series['title']}: no multi-season pack ({len(candidates)} candidates, {'none fits the free space' if candidates else 'none acceptable'})")
            continue
        key, seasons, release = max(fits, key=lambda c: c[0])
        grab(sonarr, series, release, seasons, missing, cfg)
        free -= release["size"]
    return 0


def main() -> int:
    with open(os.environ.get("SEASON_PACKS_CONFIG", "/scripts/season-packs.json")) as handle:
        cfg = json.load(handle)
    return run(Sonarr(cfg["url"], os.environ["SONARR_API_KEY"]), cfg)


if __name__ == "__main__":
    sys.exit(main())
