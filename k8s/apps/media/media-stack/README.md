# media-stack — Jellyfin + the *arr apps

Design, options and decisions: [`docs/media-architecture.md`](../../../../docs/media-architecture.md).

This chart is the foundation every media app is added to. Today it holds the foundation and the indexer/library managers:

| Template | What |
|---|---|
| `namespace.yaml` | `media-stack`, PodSecurity `baseline` enforced (no privileged namespace, no VPN) |
| `pvc-media.yaml` | **`media-library`**: the ONE volume for downloads and library (static NFS PV on the `esxi` pool `jbod`, dataset `jbod/k8s/media-stack-downloads`, 2 Ti quota, RWX) |
| `cronjob-selftest.yaml` | hourly: creates the folder layout and proves `torrents/` -> `media/` can hardlink (one mount, one device, link count 2) |
| `cronjob-audit.yaml` | daily: finds files that were **copied** instead of hardlinked (same size, link count 1 in both trees); fails => alert |
| `prometheusrule.yaml` | alerts: `MediaImportCopiedFiles`, `ArrBootstrapFailing`, `ConfigarrFailing`, `MediaHardlinkSelfTestFailing`, `MediaMetricsTargetDown`, `ArrHealthError`, `BazarrHealthIssue`, `QBittorrentApiUnreachable` |
| `servicemonitor.yaml`, `networkpolicy-prometheus.yaml`, `qbittorrent-exporter.yaml` | **Prometheus**: what is scraped and who may reach it, see [Monitoring](#monitoring) |
| `networkpolicy-default-deny.yaml` | default deny ingress; components add their own allow policies |
| `arr-db.yaml`, `networkpolicy-arr-db.yaml`, `arr-*.sealedsecret.yaml` | Postgres (CloudNativePG `arr-db`) for the arrs + their random sealed secrets (`scripts/media-secrets.py`) |
| `arr.yaml` | **Prowlarr, Sonarr, Radarr**: one template over `arr` in `values.yaml` (config PVC on `nvme`, Service, Deployment, NetworkPolicy) |
| `flaresolverr.yaml` | Cloudflare challenge solver for Prowlarr's public indexers (only Prowlarr may call it) |
| `qbittorrent.yaml` | **qBittorrent** (torrents, no VPN): config PVC, first-start seed config, Deployment on the whole `/data`, ingress = authentik + arr apps, **egress = DNS + public internet only** |
| `docs/torrents.md` | every Prowlarr torrent definition: the account-free ones that are enabled, the ones that did not work, and the ~550 that need an account (to choose from) |
| `bootstrap.yaml`, `files/arr_bootstrap.py` | **arr-bootstrap** CronJob (every 10 min, idempotent): qBittorrent preferences/categories, Sonarr/Radarr root folders + download client + hardlink setting, Prowlarr applications + FlareSolverr proxy + indexers (public ones, plus p2pbg when its credentials exist), Bazarr languages/profile/providers/arr connections, **Cleanuparr** (admin account, arr instances, qBittorrent, queue cleaner) |
| `bazarr.yaml` | **Bazarr** (subtitles): config PVC, seed `config.yaml` with the API key, Deployment on the whole `/data` (writes `<video>.<lang>.srt` next to the file), NetworkPolicy |
| `configarr.yaml` | **Configarr** CronJob (every 6 h): TRaSH quality profiles + custom formats + Jellyfin-friendly naming in Sonarr/Radarr, plus our Bulgarian / dual-audio formats |
| `cleanuparr.yaml`, `arr-db-cleanuparr.sealedsecret.yaml` | **Cleanuparr** (removes dead downloads): state in Postgres role/database `cleanuparr` of `arr-db` (`DATABASE_PROVIDER=postgres`), `/config` on its own small PVC; configured by arr-bootstrap through its API |
| `maintainerr.yaml` | **Maintainerr** (rule-based clean-up of unwatched/unrequested media): SQLite on its own config PVC (it has no Postgres option), no media mount, NetworkPolicy = authentik only; connections entered once in its UI, see [Maintainerr](#maintainerr) |
| `jellyfin.yaml` | **Jellyfin** (player): NVENC on the GPU node, config + image cache on `nvme`, transcodes on an emptyDir, the library mounted **read-only** at `/data`, optional plain-HTTP LAN address |
| `seerr.yaml` | **Seerr** (requests): Postgres role `seerr` in `arr-db`, settings on its own volume, users sign in with their Jellyfin account |
| `jellyfin-admin.sealedsecret.yaml`, `media-credentials.sealedsecret.yaml` | optional: YOUR p2pbg / OpenSubtitles accounts (`scripts/media-credentials.py`) |
| `httproute-*.yaml` | **generated** (`python3 -I hack/lint/exposure.py`): `prowlarr|sonarr|radarr|qbittorrent|bazarr|cleanuparr|maintainerr.lan` behind the authentik login; `jellyfin.lan`/`jellyfin.ogizhelev.com` and `seerr.lan`/`seerr.ogizhelev.com` (own accounts, no proxy; public through the Cloudflare tunnel) |

## Dead downloads: Cleanuparr, slots and minimum seeders
- qBittorrent counts a torrent that is still "downloading metadata" as active. Dead magnets (nobody seeds them) used to fill all
  `max_active_downloads` slots and everything else stayed queued. Now `max_active_downloads` is 10 and `dont_count_slow_torrents`
  is on (a torrent below 2 KiB/s for 60 s no longer holds a slot), so one dead torrent cannot block the queue.
- **Cleanuparr** (`cleanuparr.lan`, behind the authentik login) watches the Sonarr/Radarr queues every 2 minutes: a torrent stuck in
  metadata, stalled with no progress (public trackers, 6 strikes = ~12 minutes), or errored is removed from qBittorrent, blocklisted in the arr,
  and a replacement is searched. Its database is the `cleanuparr` role in `arr-db`, like the other apps. arr-bootstrap creates its
  admin account (password derived from the Prowlarr key, only needed outside the pod network), the Sonarr/Radarr instances, the
  qBittorrent client and the rules; the pod network needs no login (`trustedNetworks`), the UI is reached through authentik.
- **Seeker** (every 2 minutes, ONE search per run, replacements first; `bootstrap.cleanuparr.seeker`): after a removal Cleanuparr searches a replacement itself, except for a
  release that came back after it was removed (the same torrent re-grabbed from another indexer under a slightly different title):
  that one is skipped on purpose ("Replacement search was not triggered", to avoid a grab/remove loop). Proactive search searches the
  monitored items that are still missing, each at most once a day (Sonarr: a whole season per search, so season packs are found as well as single episodes), and lets items whose searches keep finding nothing rest, so nothing
  waits for a manual search.
- **Malware Blocker** (every 5 minutes) and **Blacklist Sync** (hourly), both with the official `blacklist_permissive` list
  (`bootstrap.cleanuparr.malwareBlocker|blacklistSync`): a torrent whose files are all executables/scripts/archives/disk images/.nfo/.txt
  is removed, blocklisted in the arr and searched again (fake "episodes" that are only a `.exe`); blocked files next to real ones are not
  downloaded. Sync writes the list into qBittorrent's *Excluded file names* (switched on by `excluded_file_names_enabled`), so they are never
  fetched at all. Video, audio and subtitles are never on the list; private-tracker torrents are never touched.
- **Download Cleaner** (hourly) STOPS finished torrents (they stay in qBittorrent with their files) once they reached ratio 1.0 or
  seeded 24 hours (rule for the `tv` and `movies` categories, `bootstrap.cleanuparr.downloadCleaner`; `action: Delete` would remove
  them instead). `torrents/` and `media/` hold the same data through hardlinks, so space comes back only when the torrent is deleted
  (in qBittorrent, "delete files") AND the library file is deleted (Radarr/Sonarr).
- **Failed imports**: a download the arr cannot import (blocked/failed, any reason; public trackers only) is removed with its files
  after 6 strikes (~12 min), blocklisted in the arr, and a replacement is searched (`queueCleaner.failedImportMaxStrikes`).
- **Minimum seeders** is `bootstrap.minimumSeeders` (3) per Prowlarr indexer (`appMinimumSeeders`), overridable per indexer
  (`minimumSeeders: 1` for the trackers that report a constant seeder count, e.g. Zamunda LIFE). Existing indexers get the value
  in batches (the per-run budget), and only while the field is still empty, so a value you set in Prowlarr stays.
- First rollout of a NEW sealed DB role: `python3 scripts/media-secrets.py --missing` seals only the files that do not exist yet,
  existing passwords stay untouched.

## Maintainerr
`maintainerr.lan` (authentik login). Frees storage by rules: media that nobody watches is COLLECTED (a collection in Jellyfin, so the
family can see what is leaving), waits the grace period, then is deleted: in Radarr/Sonarr (the files in `media/`), in Seerr (the request)
and in qBittorrent (the torrent and its files, so `torrents/` is freed too; a torrent that is cross-seeded keeps its data). Its database
is SQLite on the `maintainerr-config` volume, NOT `arr-db`: Maintainerr has no Postgres support. Back that volume up like Jellyfin's.

arr-bootstrap sets it up with keys the cluster already has (nothing to copy by hand): the Jellyfin API key, the Radarr/Sonarr keys, the
Seerr key, qBittorrent through the pod network (no password); the log shows `maintainerr: ... connected`. It then creates four rule
groups ONCE (tune or switch them off in the UI, the job never reverts them; thresholds in `bootstrap.maintainerr`):

| Rule group | Collects when (all conditions) | Deleted |
|---|---|---|
| Movies: never watched | added > 180 days ago, nobody played it | 30 days after collected |
| Movies: not watched for a long time | last played > 365 days ago, added > 365 days ago | 30 days after collected |
| Shows: never watched | no episode played, no new episode for 180 days | 30 days after collected |
| Shows: not watched for a long time | last episode played > 365 days ago, no new episode for 180 days | 30 days after collected |

Safety: a running show (new episodes in the last 180 days) is never collected; the first run only collects; to keep an item, exclude it
in Maintainerr or add it to a collection you protect there. To watch before anything is deleted: open `maintainerr.lan` > Collections.
Space is only freed when the data is gone everywhere, which is what the delete does (arr + Seerr + torrent).

## How the arr pods run

- **Non-root, read-only rootfs, no capabilities** (uid/gid 1000 = `identity`), on PodSecurity `baseline`. The linuxserver images use s6-overlay,
  which refuses to start as uid 1000 when `/run` belongs to root, so a tiny `chown-run` initContainer (root, **only `CAP_CHOWN`**, touches only the
  in-memory `/run`) hands it over. Verified locally with the pinned digests: API answers, Postgres in use, a hardlink made in Radarr's container to a file
  made in Sonarr's succeeds on the shared `/data`.
- **Login**: `AUTH__METHOD=External`, `AUTH__REQUIRED=Enabled` — the UI trusts the reverse proxy (authentik), the **API stays behind the API key**
  (`arr-api-keys`, same keys that Prowlarr/Seerr/Configarr use). The NetworkPolicy of each app admits only the authentik server pods and the apps in `allowFrom`.
- **Database**: Postgres via `<APP>__POSTGRES__*` env (databases created by `arr-db.yaml`; the apps do not create them). No SQLite on a zvol.
- **Update policy**: the apps' built-in updater is off (`UPDATE__MECHANISM=Docker`); Renovate bumps the digest-pinned tag (`version-<upstream>` for linuxserver, see `.github/renovate.json5`).
- Add `<name>.lan` etc. to your LAN DNS only if external-dns/Pi-hole has not created it (the route's hostname is picked up automatically).

## Monitoring

Prometheus (kube-prometheus-stack) scrapes every app through `servicemonitor.yaml`; the namespace is default-deny, so `networkpolicy-prometheus.yaml` admits the
Prometheus pod to each exporter port and nothing else. Grafana: dashboard **Media stack** (folder *Media*, `monitoring-config/media-stack-dashboard`).

| App | Source of the metrics | Examples |
|---|---|---|
| Sonarr, Radarr, Prowlarr, Bazarr | an **exportarr** sidecar per pod (`exporter` container, port `metrics` 9707): reads the app's API on `127.0.0.1` with the key from `arr-api-keys` | `sonarr_episode_missing_total`, `radarr_movie_downloaded_total`, `*_system_health_issues`, `prowlarr_indexer_enabled_total`, `bazarr_subtitles_wanted_total` |
| qBittorrent | its **own Deployment** `qbittorrent-exporter` (the qBittorrent pod's egress is locked down, so no sidecar): reads the API through the Service, password-less like the arrs | `qbittorrent_torrents_count{status}`, `qbittorrent_total_peer_connections`, `qbittorrent_up` |
| Jellyfin | its native `/metrics` (`EnableMetrics`, set by arr-bootstrap, which restarts Jellyfin once when it flips it on) | .NET runtime, `http_request_duration_seconds_*`; **no** sessions or streams (GPU: nvidia-gpu-exporter) |
| arr-db (Postgres) | CloudNativePG PodMonitor + its own dashboard | |
| Seerr, FlareSolverr | none (no metrics endpoint) | pod availability: kube-state-metrics alerts of kube-prometheus-stack |

`/metrics` of Jellyfin is unauthenticated and therefore also reachable on `jellyfin.lan` and the LAN address (runtime counters only, no media data).
A new component with metrics: expose a `metrics` port, add it to the `media-stack.metricsTargets` helper (one ServiceMonitor entry and one NetworkPolicy come from it).

## Rules for adding a component (enforced by `hack/lint/tests/test_media_stack.py`)

- Mount the claim `media-library` **whole**, at `media.mountPath` (`/data`), **never with `subPath`** and never a second volume below `/data`:
  separate mounts make `link(2)` fail with `EXDEV` and Sonarr/Radarr silently copy.
- Use the helpers in `templates/_helpers.tpl` (`media-stack.podSpec`, `containerSecurity`, `volume`, `volumeMount`): same
  uid/gid/umask (`identity` in values; `fs.protected_hardlinks=1` on the nodes), `fsGroupChangePolicy: OnRootMismatch`, hardened
  containers. The volume is RWX NFS, so nothing is tied to a node: every app and CronJob is listed in `placement.offGpu` and runs on a
  worker; only Jellyfin is pinned (GPU node, NVENC). That keeps the GPU node's RAM and its network path to esxi for Jellyfin and Frigate.
- Sonarr/Radarr paths must equal qBittorrent's (`/data/torrents/<category>`): no Remote Path Mapping.

## Owner one-offs

- ZFS dataset `jbod/k8s/media-stack-downloads` on `esxi` (quota 2T, recordsize 1M), exported over NFSv4 to the node IPs (`/etc/exports.d/jbod.exports`).
  The pool is a stripe without redundancy.
- Growing the volume: raise the zfs quota on esxi first, then `media.size` in `values.yaml`.
- Run the self-test right after the first sync: `kubectl -n media-stack create job --from=cronjob/media-selftest selftest-now`.

## qBittorrent without a VPN

- Egress `NetworkPolicy`: kube-dns + `0.0.0.0/0` **except** RFC1918, CGNAT, link-local/metadata, loopback. A compromised or malicious torrent cannot
  reach the LAN, the nodes, other pods, the API server or Vault. (The trade-off of no VPN: peers see the home IP; the owner decided this.)
- No inbound peer port is forwarded: outbound-only peers work, connectability is lower. Forwarding a port later = a MikroTik dst-nat to a dedicated
  LoadBalancer IP + `listen_port` in `bootstrap.qbittorrent.preferences`.
- Its WebUI accepts the **pod network without a password** (`WebUI\AuthSubnetWhitelist`, seeded once, kept in `bootstrap` preferences). That is safe only
  because the ingress policy admits nothing but the authentik proxy and the apps in `allowFrom` (pinned by `test_media_stack.py`). `qbittorrent.podNetwork`
  must equal the cluster pod CIDR (`10.244.0.0/16`).
- Seeding: public trackers, ratio 1.0 then pause. Files stay hardlinked into `media/`, so deleting a torrent in qBittorrent keeps the library copy.

## arr-bootstrap

`files/arr_bootstrap.py` (stdlib only) is the only place where the apps are wired together; edit `bootstrap` / `arr` in `values.yaml`, never click it
together. Objects are written only when they differ (a converged run = 0 writes). Masked secrets are not compared: after rotating an API key set
`ARR_BOOTSTRAP_FORCE=1` for one run (`kubectl -n media-stack create job --from=cronjob/arr-bootstrap x --dry-run=client -o yaml`, add the env, apply).
Public indexers are created once (tune them in Prowlarr afterwards); one that is down only warns. A failing target fails the Job (alert `ArrBootstrapFailing`).
Tested in `hack/lint/tests/test_arr_bootstrap.py` against an in-process fake and rehearsed with the pinned images (Docker).

## Subtitles and audio languages (English + Bulgarian)

- **Subtitles, automatic for everything**: arr-bootstrap gives Bazarr the language profile "English + Bulgarian" and makes it the default for NEW
  series and movies (`serie_default_*`, `movie_default_*`); Bazarr itself syncs the existing library from Sonarr/Radarr. Providers without an
  account cover Bulgarian: `subssabbz`, `subsunacs`, `yavkanet`, `vladoonmooo` (plus `podnapisi`, embedded subs). OpenSubtitles.com is added when
  its credentials are sealed. `minimum_score` 80 (series) / 65 (movies) is lower than Bazarr's default on purpose: Bulgarian providers rarely match a
  release name exactly. Raise it if wrong subtitles show up.
  **Audio-aware**: the Bulgarian entry of the profile has Bazarr's "exclude when the audio is this language" flag (`bazarr.audioExclude`), so Bulgarian-audio and
  dual releases get no Bulgarian subtitles, while English-only and original-audio releases get English AND Bulgarian (whatever the providers find).
- **Language tiers (strict)**: nothing can be forced, a release either carries a Bulgarian track or it does not. Configarr adds our custom
  formats to the Sonarr and Radarr profiles (`values.yaml` -> `configarr.bulgarian`, identical numbers for both), best first: **(1) Bulgarian audio
  only** (+7500: Bulgarian parsed, no English, no "Dual Audio" tag), **(2) dual audio** (+5000: "Dual Audio EN+BG", or "Dual Audio tag + BG"), **(3) English
  only** (+2500), **(4) the title's own original audio** (0). The tiers are exclusive (a release matches one) and each tier's WORST release outranks the
  BEST of the tier below (a test pins it against `qualityScoreMax` = TRaSH's best formats + the resolution bonus), so the language decides before the quality:
  an SD Bulgarian release beats an HD dual one, which beats a Remux-quality English one. They never beat TRaSH's negative "unwanted" formats (-10000)
  or the profile minimum. The formats evaluate the language Sonarr/Radarr PARSE from the title (`BG`, `BGAUDIO`, `Bulgarian`, `ENG.BG`; "BG subs" does not
  count). A release whose name does not say it has Bulgarian audio cannot be detected (it lands in the English tier, or, once imported, Sonarr/Radarr
  read the real audio tracks and re-score the file).
- **One profile only**: Sonarr and Radarr ship stock profiles (Any, SD, HD-720p, HD-1080p, Ultra-HD, ...) without our language scoring. arr-bootstrap
  moves every series/movie that sits on one to the Configarr profile and then DELETES the emptied stock profiles (`bootstrap.qualityProfile.removeStock`),
  so nothing else can be picked. Reason: Seerr's request dialog sent the stock profile "Any" for some requests, and Radarr searches the moment a movie
  is added, with the profile it is added with: for I, Robot that was an upscaled 2160p disc image (the move to the managed profile came minutes later).
  A profile of your own is never touched; one that an app still uses is kept.
- **Multi-season packs** (`season-packs` CronJob, `files/season_packs.py`, `seasonPacks` in `values.yaml`): Sonarr itself refuses a release that holds
  several seasons ("Multi-season releases are not supported"), however good the profile score. Every 30 minutes this job looks at series with missing
  aired episodes in 2+ seasons, reads Sonarr's own release list and takes the best pack that covers 2+ of those seasons: language tier first (Bulgarian
  only > dual > English > original), then seasons covered, then seeders. Everything else Sonarr checks still holds (blocklist, seeders, foreign audio,
  negative scores, the series name in the title); unknown quality is accepted only for Bulgarian-only/dual packs; a pack bigger than `maxPackGiB` or
  that would leave less than `minFreeGiB` free is skipped. It grabs through Sonarr (override grab, exactly the missing episodes), so the download is
  tracked, in the `tv` category and cleaned by Cleanuparr (a dead pack is removed and blocklisted, the next candidate follows on the next run); a
  finished pack Sonarr leaves unimported is imported file by file. Seasons a pack does not cover (a pack S01-S03 leaves S04-S07) stay with Sonarr's
  own searches: single episodes, season packs, other multi-season packs. **It started as a dry run and is live now** (`seasonPacks.dryRun: false`; true = the log only says what it
  would grab). The mis-parsed bundles ("S01 to 5" read as season 1) are still blocked for Sonarr
  by the `Multi-season pack` format; this job judges them itself and sees that they hold several seasons.
- **Missing items** (`missing-search` CronJob, hourly, `files/missing_search.py`, `missingSearch` in `values.yaml`): Sonarr and Radarr search an item once when it is added and afterwards only read the RSS feeds (new uploads), so an episode or movie that was not available then is never looked for again. The job searches the `perRun` (10) least recently searched missing items of each app (movies only once released) and skips any searched within `minHoursBetween` (24 h), so every missing item is tried about once a day without a burst against the ~60 indexers. `dryRun: true` only logs.
- **What gets downloaded automatically (profile rules, `values.yaml` -> `configarr`)**, the same for Sonarr and Radarr: any English or Bulgarian release is acceptable
  unless TRaSH marks it unusable (LQ groups, BR-DISK, upscales, ...: -10000). Deliberately NOT refused any more, because old series were left with nothing
  to download (Boston Legal: every 70-127-seed season pack is x265; Elementary: RARBG/ZMNT x265 packs): **x265 (HD)** scores 0 (was -10000, so x264 and
  tiered groups still win on their own score), **SD without Bulgarian audio** scores 0 (a last resort behind every HD release, replaced by an upgrade as soon
  as HD appears), and the **minimum size per minute** is lowered to ~40 % of TRaSH's (x265 is half the size; `minSizes`). A **Multi-season pack** format
  (Sonarr only) blocks multi-season torrents that Sonarr misreads as one season (126 GB "S01 to 5 (Complete)"). Still outside what a profile can do: Sonarr
  does not support multi-season packs, and it will not grab a season pack over episodes you already have with a higher score (a season that holds
  Bulgarian-audio episodes keeps them: grab such a pack by hand in Interactive Search, Sonarr imports only what is missing).
- Jellyfin (next PR) is set to prefer Bulgarian/English audio and subtitles per user.
- Run Configarr once right after the first sync: `kubectl -n media-stack create job --from=cronjob/configarr configarr-now`. It creates the profiles
  `WEB-1080p` (Sonarr) and `HD Bluray + WEB` (Radarr); pick them for new series/movies (Seerr will default to them).

## Private tracker p2pbg

`p2pbg` (Prowlarr's native definition; PAY2DL: downloads can cost credits, check your account and its ratio/seeding rules) is added only when its
credentials exist. Seal them, never type them anywhere else: `scripts/media-credentials.py` (hidden prompts, kubeseal, writes
`templates/media-credentials.sealedsecret.yaml`), commit, push; arr-bootstrap picks them up on its next run (<= 10 min) and logs
`indexer p2pbg created`. Changed credentials are re-applied by the same job. Priority 10 (preferred over public indexers). qBittorrent pauses seeding at
ratio 1.0 (`bootstrap.qbittorrent.preferences`): raise it if the tracker requires more. Magnet links work only on the VIP tier; the `.torrent`
files are fetched through Prowlarr either way.

## Watching and requesting (Jellyfin + Seerr)

```
Seerr (seerr.lan: search, Request) -> Radarr/Sonarr (Configarr profiles) -> Prowlarr -> qBittorrent -> hardlink into /data/media
   -> Bazarr (en+bg subtitles) -> Jellyfin (jellyfin.lan, or http://<lan.loadBalancerIP>:8096 for TVs/phones that do not trust the internal CA)
```

- **One-time owner step**: `scripts/media-credentials.py --secret jellyfin-admin` (you choose the Jellyfin administrator name and a strong
  password), commit, push. Within 10 minutes arr-bootstrap completes Jellyfin's first-start wizard with it (libraries `Movies` = `/data/media/movies`,
  `Shows` = `/data/media/tv`, NVENC on, real-time monitor, no local metadata files), signs Seerr in with it (that first sign-in IS Seerr's setup),
  enables the libraries, connects Radarr/Sonarr with the Configarr profiles and finishes Seerr's wizard. Without the secret nothing breaks: set both up by
  hand in the browser. Run Configarr first (profiles must exist) or the log says `radarr has no quality profile ...` and retries every run.
- **Users**: create them in Jellyfin (Dashboard -> Users); they sign in to Seerr with the same account (Seerr imports them on first sign-in).
  Users who have no audio/subtitle preference get Bulgarian audio + Bulgarian subtitles when the audio is in another language (once; their own
  choice is never overwritten).
- **New files show up on their own**: Sonarr and Radarr each get a Connect > "Emby / Jellyfin" notification (arr-bootstrap creates a Jellyfin API key `arr-bootstrap` for it) that updates the library right after an import, upgrade, rename or delete. Jellyfin's real-time monitor (inotify on the shared volume) is on as well and catches manual changes; the 12-hourly library scan is the last fallback. Events: `bootstrap.jellyfin.libraryUpdate`.
- **Recording Live TV**: arr-bootstrap sets Jellyfin's recording folder to `/recordings` (60 s early, 120 s late, sub-folders per series/movie). That is the
  separate `jellyfin-recordings` volume (`jellyfin.recordingsSize`, 50Gi on nvme by default): the media volume stays whole, once and read-only for the player,
  and a runaway recording can only fill its own volume. Schedule from the guide (Live TV > Guide > record). Keep what you want by moving it into the library.
- **Home-screen tile pictures**: `files/tiles/{movies,shows,livetv,recordings}.jpg` (1280x720) are uploaded by arr-bootstrap as the picture of the Movies, Shows, Live TV
  and Recordings tiles; replace a file and the next run (10 min) uploads it. Live TV needs a tuner and Recordings a recording folder before their tiles exist (retried).
- **Branding / theme**: `files/branding/jellyfin.css` (orange accent from the wordmark, dark palette, rounded hover-lifting cards, pill buttons, themed
  scrollbars) and `files/branding/logo.png` (the wordmark, replaces the Jellyfin logo in the header and on the login page) are applied by arr-bootstrap as
  Jellyfin's Custom CSS (the logo is inlined into the CSS as a data URI). Edit the files, not the UI (the next run, 10 min, restores them); set
  `bootstrap.jellyfin.branding: false` to hand the CSS back to the UI. Jellyfin 12 themes through `--jf-*` CSS variables: change the colours in the `:root` block.
- **Browser tab icon**: `files/favicon/` (the triangle emblem of the wordmark: `favicon.ico` + home-screen `touchicon*.png`). The icons are files inside the Jellyfin
  image (Custom CSS cannot change them), so the init container `web-icons` copies the web client (60 MB) into an emptyDir, swaps the icons by glob and Jellyfin serves
  that copy (`JELLYFIN_WEB_DIR=/web`). A glob that matches nothing (Jellyfin changed its web layout) fails the pod loudly. `jellyfin.favicon: false` = stock icons.
  Browsers cache favicons hard: close the tab / hard-refresh, or open the site once in a private window to see it.
- **Live TV (bulsatcom IPTV)**: arr-bootstrap adds one M3U tuner and one XMLTV guide to Jellyfin, pointing at the gateway's in-cluster Service
  (`bulsatcom.bulsatcom.svc.cluster.local:8080/playlist.m3u` and `/epg.xml`), both with the gateway's access token from the sealed `iptv-token`
  secret (`scripts/media-credentials.py --secret iptv-token`; rotate = run it again, the bootstrap updates both URLs in place). Threadfin is not needed
  for Jellyfin. The gateway has no HTTPRoute any more and builds the playlist's stream and logo links from the Service name Jellyfin calls it by (`publicBaseUrl` empty), so everything stays in the cluster over plain HTTP. Set `tuner.options.TunerCount`
  to the number of simultaneous streams your Bulsat plan allows. Live TV only works while the gateway itself can log in to Bulsat (check its logs first).
- **Gateway access** needs a `CiliumNetworkPolicy` per app (`fromEntities: ingress`): the namespace is default-deny and a Kubernetes
  NetworkPolicy cannot name the Gateway proxy. The LAN address adds `world`/`host`/`remote-node` on port 8096 only.
- Jellyfin transcodes with **NVENC**: the GPU is shared by time-slicing with Frigate and Ollama (4 replicas), so a heavy transcode and Frigate
  detection compete for the same chip. Direct play (no transcode) costs nothing.
