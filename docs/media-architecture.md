# Media stack architecture (Jellyfin + the *arr stack)

Status: **design, nothing deployed yet.** Researched 2026-12-12; versions below are what upstream shipped that day (Renovate
pins the real ones). Items tagged **[verify]** were not proven on this cluster and get a test in the first rollout PR.

Goal: request a title in Seerr and have it appear in Jellyfin with **zero extra data IO between "download finished" and
"playable"** (a hardlink or a rename, never a copy), with every setting that can live in Git living in Git and every secret
a Sealed Secret.

- [1. Components and the options considered](#1-components-and-the-options-considered)
- [2. Request flow](#2-request-flow)
- [3. Storage: one filesystem, no copies](#3-storage-one-filesystem-no-copies)
- [4. Why Sonarr/Radarr silently copy, and the guard rails](#4-why-sonarrradarr-silently-copy-and-the-guard-rails)
- [5. Placement on the cluster](#5-placement-on-the-cluster)
- [6. Network, exposure and access (no VPN)](#6-network-exposure-and-access-no-vpn)
- [7. GitOps: what is declarative, what is not](#7-gitops-what-is-declarative-what-is-not)
- [8. IO and performance tuning](#8-io-and-performance-tuning)
- [9. Repository layout and rollout](#9-repository-layout-and-rollout)
- [10. Decisions for the owner](#10-decisions-for-the-owner)

## 1. Components and the options considered

| Role | Choice | Why / alternatives |
|---|---|---|
| Indexers | **Prowlarr** (v3.1) | Pushes indexers into Sonarr/Radarr by API (sync levels *Add and Remove only* / *Full* / *Disabled*, tags select which indexer goes where). **Jackett** (v0.25, still released daily) works too but every indexer must be added by hand to every app as a Torznab feed, and it has no sync. Pick Jackett only if a tracker exists solely there. |
| Cloudflare-protected trackers | **FlareSolverr** (v3.5) or **Byparr** as a Prowlarr *indexer proxy* | Both are in an arms race with Cloudflare and CAPTCHA solving does not work; deploy it only when a needed indexer demands it. Optional, tag-scoped. |
| TV / movies | **Sonarr** (v4.0 stable, v5 is pre-release) and **Radarr** (v7) | Radarr v7 and Sonarr v5 add OIDC; we do not need it (authentik proxy sits in front, `AUTH__METHOD=External`). Stay on stable Sonarr v4 until v5 leaves pre-release. |
| Download client | **qBittorrent** (5.3) and/or a Usenet client (**SABnzbd**); **no VPN** (owner decision) | See [section 6](#6-network-exposure-and-access-no-vpn): qBittorrent connects directly from the home IP; Usenet needs a paid provider + indexer but is a private TLS connection to the provider and imports by a pure rename. Deluge/Transmission are lighter but weaker and gain nothing here. |
| Media server | **Jellyfin** (v12.4) | NVENC on the RTX 4000 (driver >= 520.56). Plex/Emby are proprietary, no benefit. Jellyfin is SQLite-only (no Postgres): its config lives on an `nvme` PVC. |
| Requests | **Seerr** (v3.5) | The merged successor of Overseerr + Jellyseerr (`ghcr.io/seerr-team/seerr`). Supports Jellyfin, Sonarr, Radarr, Postgres. **No native OIDC yet** (upstream PR #2715 is open): users sign in with their Jellyfin account. |
| Subtitles | **Bazarr** (v1.6) | Worth it; reads/writes next to the media files. |
| Housekeeping | **Cleanuparr** (v2.11) | Removes stalled/failed downloads from qBittorrent and the arr queues. Optional, phase 3. |
| Archive extraction | **Unpackerr** | Only if releases come as `.rar` (extraction is real IO). Skip until seen. |
| Config as code | **Configarr** (v1.41) as a CronJob | Manages custom formats, quality profiles, naming, media management, root folders, download clients, delay profiles from YAML with `!secret`/`!env`. **Recyclarr** (v9) is the alternative; v9 became a server with its own scheduler and covers fewer areas. **Buildarr** is dormant (last release 2024). Profilarr is a UI app, not GitOps. |
| Skipped | Autobrr (private-tracker racing), Tdarr/FileFlows (re-encoding), Maintainerr (optional later) | Not part of "request -> play". |

Images: prefer **linuxserver** images (documented non-root and read-only-rootfs support) or **hotio**; both configure
UID/GID through `PUID/PGID/UMASK`, which in Kubernetes we replace with `runAsUser/runAsGroup` + `UMASK` (**[verify]**
per image that the entrypoint does not need root when `PUID/PGID` are unset). Seerr runs as UID 1000 (`node`), config
in `/app/config`.

## 2. Request flow

```mermaid
flowchart LR
  U([User]) -->|requests a title| SE[Seerr]
  SE -->|add series / movie| SO[Sonarr]
  SE -->|add movie| RA[Radarr]
  SO & RA -->|search| PR[Prowlarr]
  PR -->|Torznab / Newznab| IDX[(Indexers)]
  PR -. optional, tagged .-> FS[FlareSolverr]
  SO & RA -->|send torrent / nzb + category| QB[qBittorrent]
  QB ==>|direct egress + one forwarded port| NET((Internet / swarm))
  QB -->|writes /data/torrents/tv, /movies| DATA[("one volume, one mount: /data")]
  SO & RA -->|completed? hardlink into /data/media| DATA
  BA[Bazarr] -->|subtitles next to the file| DATA
  JF[Jellyfin] -->|reads /data/media read-only, NVENC transcode| DATA
  SO & RA -. library refresh .-> JF
  JF -->|stream| U
  CA[Configarr CronJob] -. profiles, naming, download clients .-> SO & RA
  CL[Cleanuparr] -. prunes stalled .-> QB
```

The same flow as a sequence, with the filesystem operation at each step (this is what must stay a metadata-only operation):

```mermaid
sequenceDiagram
  autonumber
  participant U as User
  participant SE as Seerr
  participant SO as Sonarr / Radarr
  participant PR as Prowlarr
  participant QB as qBittorrent
  participant FS as /data (one ext4/xfs filesystem)
  participant JF as Jellyfin
  U->>SE: request "Show S01"
  SE->>SO: API: add + monitor (root folder /data/media/tv)
  SO->>PR: search (Torznab)
  PR-->>SO: releases (indexer sync keeps this list in Git-managed state)
  SO->>QB: add torrent, category "tv" (save path /data/torrents/tv)
  QB->>FS: write pieces to /data/torrents/tv/Show.S01... (the ONLY data write)
  QB-->>SO: completed (path reported is /data/torrents/tv/..., same string Sonarr sees)
  SO->>FS: hardlink /data/torrents/tv/x.mkv to /data/media/tv/Show/S01/x.mkv (0 bytes written)
  Note over QB,FS: qBittorrent keeps seeding the same inode, nothing is moved or copied
  SO->>JF: refresh library (or Jellyfin real-time monitor notices)
  JF->>FS: read-only scan + ffprobe (no write to media)
  U->>JF: play
  JF->>FS: direct play reads the file / NVENC transcode writes to scratch emptyDir
```

Usenet variant: SABnzbd downloads to `/data/usenet/incomplete`, renames into `/data/usenet/complete/tv` (same filesystem, atomic
`rename`), and Sonarr/Radarr **move** (rename) it into `/data/media/tv` because nothing needs to seed. Still zero copy.

## 3. Storage: one filesystem, no copies

A hardlink (and an instant `rename`) only works **inside one mounted filesystem**. `link(2)` fails with `EXDEV` between two
mounts, **even two bind mounts of the same filesystem** (man 7 `link(2)`; TRaSH Guides say the same). That is the whole design
constraint, and it rules out the usual Kubernetes habits:

| Pattern | Hardlink works? |
|---|---|
| One PVC mounted **whole** at `/data` in every container that touches downloads or library | yes |
| Two `volumeMounts` with `subPath` (`/data/torrents` + `/data/media`) of one PVC | **no**: each `subPath` is its own bind mount -> `EXDEV` -> Sonarr silently copies |
| Two PVCs (downloads PVC + media PVC), or an `emptyDir` for downloads | **no**: different filesystems |
| In-cluster NFS server on the zvol, clients mount the export root | yes (NFS `LINK`/`RENAME`), but adds an NFS layer, attribute-cache lag, stale-handle risk **[verify]** |
| Longhorn RWX, CephFS/Rook, JuiceFS, Proxmox virtiofs | not worth it on one host (second storage system / unsupported on Talos) |

Chosen design:

- **One RWO PVC `media-data` on the HDD pool**, whole-mounted at `/data` by every component, no `subPath`.
  RWO means *one node*, not one pod, so several pods on the same node share it (RWOP would forbid that; do not use it).
  The Proxmox CSI volume is a zvol attached to one VM, so the node is fixed; all media pods must run there (section 5).
- Layout inside the volume (TRaSH): 
  ```
  /data
  ├── torrents/{tv,movies}          qBittorrent save paths (category = folder)
  ├── usenet/{incomplete,complete/{tv,movies}}
  └── media/{tv,movies}             Jellyfin libraries, Sonarr/Radarr root folders
  ```
- **Same path everywhere**: qBittorrent, Sonarr, Radarr, Bazarr, Jellyfin all see `/data/...` identically. No Remote Path Mapping.
- Pods mount it with `fsGroupChangePolicy: OnRootMismatch` (or no `fsGroup` and a one-time chown): the default recursive
  chown of a multi-TB volume at every mount would stall each pod start.
- New StorageClass **`hdd-media`** next to `hdd`, backed by its own Proxmox storage `hdd-media` (ZFS dataset `hdd/k8s/prod-media`, `volblocksize 16k`, own quota; owner steps in section 9): `cache: none`, `mountOptions: [noatime]`, `allowVolumeExpansion`,
  fstype **xfs** (large files, 2^32 links per inode vs ext4's 65 000, reflink as a safety net **[verify]** that Sonarr/Radarr
  use it before copying) or ext4 if you prefer the same fs as the rest of the cluster; both hardlink fine.
- Size: start at **500 Gi**, grow online (`kubectl patch` the PVC, then raise the ZFS quota of `hdd/k8s/prod-media` first; the pool is
  4x4 TB raidz1, roughly 10.9 TiB usable, shared with Frigate's 2 Ti). xfs grows online, never shrinks.
- Config/state PVCs are small and on `nvme` (`sonarr-config` 2 Gi, `radarr-config` 2 Gi, `prowlarr` 1 Gi, `qbittorrent` 1 Gi,
  `jellyfin-config` 5 Gi, `jellyfin-cache` 20 Gi, `bazarr` 1 Gi, `seerr` 1 Gi). They never need to share a filesystem with `/data`.
- The media volume is **not backed up** (re-fetchable); config PVCs and the Postgres cluster are (section 7).
- ZFS block cloning is irrelevant: the data sits in a guest filesystem inside a zvol.

## 4. Why Sonarr/Radarr silently copy, and the guard rails

Sonarr/Radarr try to hardlink when the download client is still seeding and **fall back to a copy** when that fails, without an
error. Observed causes and what this design does about each:

| # | Cause | Guard rail |
|---|---|---|
| 1 | Source and target are on different mounts (`subPath`, separate PVCs, `emptyDir`) | One PVC, whole mount at `/data`. A **conventions lint** rejects any `subPath` or second volume on `media-data`. A startup **self-test** (init container, below) fails the pod if `st_dev` of `/data/torrents` and `/data/media` differ. |
| 2 | "Use Hardlinks instead of Copy" is off | Managed by **Configarr** (`media_management`; the exact field is `copyUsingHardlinks`, **[verify]** Configarr exposes it, else a PostSync API Job sets it). |
| 3 | qBittorrent reports a different path than Sonarr sees (`/downloads` vs `/data/torrents`) -> Remote Path Mapping | Same mount path in every container; qBittorrent `Default Save Path = /data/torrents`, category save paths `/data/torrents/<cat>`; no remote path mapping is configured (Configarr `download_clients` + a test). |
| 4 | **Permissions.** The cluster runs `fs.protected_hardlinks=1` (**verified on `prod-work-gpu-00`**): a user may only hardlink a file it owns or can read **and** write. qBittorrent and Sonarr as different UIDs with `644` files => copy | Same `runAsUser`/`runAsGroup` (e.g. 1000:1000) for qBittorrent, Sonarr, Radarr, Bazarr; `UMASK=002` (files 664, dirs 775) and a shared `supplementalGroups`; Jellyfin runs read-only so it needs read only. |
| 5 | Torrent saved outside the category folder / not under `/data/torrents` | qBittorrent *Automatic Torrent Management* on, categories fixed in `qBittorrent.conf`. |
| 6 | qBittorrent "incomplete" folder on another filesystem | Default: not used (see tuning T3); if used, only the **download phase** is on scratch, completed files land in `/data/torrents` and the link contract still holds. |
| 7 | Link-count limit | xfs: effectively none; ext4: 65 000 (irrelevant at this scale). |
| 8 | Someone adds an NFS/SMB mount later | Documented as unsupported for `/data`; the lint blocks extra volumes. |

Verification that runs **in the cluster**, not just on paper:

1. **Init-container self-test** in qBittorrent, Sonarr and Radarr pods: `stat -c %d /data/torrents /data/media | uniq | wc -l`
   must be `1`, and `ln` of a temp file from `torrents/` to `media/` must succeed (then it is removed). Pod does not start otherwise.
2. **`hardlink-audit` CronJob** (daily): walks `/data/media`, and for every file with link count 1 that has a same-size sibling
   in `/data/torrents` reports it as "copied, not linked". Exposed as a Prometheus metric (`media_files_copied_total`) with an
   alert, so a regression (changed setting, new UID, new mount) is noticed the day it happens. Reports only; never deletes.
3. Existing duplicates are findable the same way and can be re-linked with `rdfind -makehardlinks`/`jdupes -L` (owner action).

## 5. Placement on the cluster

The CSI volume is bound to one node, and Jellyfin needs the GPU, which exists only on `prod-work-gpu-00` (taint
`nvidia.com/gpu.present:NoExecute`, 8 vCPU / 16 GiB, currently ~13% memory requested; Frigate has its own 2 Ti PVC there).
So **the whole media stack is pinned to the GPU node**: `nodeSelector: nvidia.com/gpu: nvidia-rtx-4000` plus the existing
toleration. Estimated requests (starting values): qBittorrent 512 Mi, Sonarr 384 Mi, Radarr 384 Mi, Prowlarr 256 Mi, Bazarr
256 Mi, Seerr 384 Mi, Jellyfin 1 Gi (+ transcode), Configarr/Cleanuparr small => about 3.5 GiB requested;
limits larger. It fits next to Frigate and Ollama but makes the GPU VM the single point of failure of the stack (it already is
for Frigate); the escape hatch if that stops being acceptable is an NFS server on the volume (section 3).

Pod topology options:

| Option | Pros | Cons |
|---|---|---|
| **A. One pod, N containers** | Same-node by construction, no affinity, one `/data` mount shared | Any image bump restarts everything; one failing container makes the pod not-ready (use per-container probes, `restartPolicy` per container) |
| **B. One Deployment per component**, `nodeSelector` on the GPU node, `strategy: Recreate` | Independent restarts/rollouts, per-app NetworkPolicy and RBAC, clearer metrics | Every pod mounts `/data` separately (fine, same filesystem, one `link()` happens inside one mount) |

**Recommendation: B** with `nodeSelector` (not `podAffinity`, which deadlocks when the anchor pod is down), `Recreate`
(RWO + app-local config), one shared PVC, a dedicated namespace **`media-stack`** (a PVC is namespaced, so everything that
shares it lives in one namespace). Jellyfin and Seerr mount `/data` **read-only**.

## 6. Network, exposure and access (no VPN)

```mermaid
flowchart TB
  subgraph Clients
    LAN([LAN browser / TV / phone])
    EXT([Remote user])
  end
  CF[Cloudflare tunnel]
  GW[Gateway shared:<br/>lan-tls 443 / https public]
  AK[authentik proxy outpost<br/>+ NetworkPolicy]
  subgraph NS["namespace media-stack (node: prod-work-gpu-00)"]
    SE[Seerr]
    JF[Jellyfin]
    SO[Sonarr] --- RA[Radarr] --- PR[Prowlarr] --- BA[Bazarr]
    QB[qBittorrent]
    DB[(CNPG arr-db<br/>sonarr, radarr, prowlarr, seerr)]
    VOL[(media-data /data)]
  end
  RT[MikroTik: dst-nat of ONE torrent port]
  NET((Internet / swarm))
  LAN -->|https://sonarr.lan ...| GW
  GW -->|admin tools only| AK --> SO & RA & PR & BA & QB
  LAN -->|https://jellyfin.lan, seerr.lan| GW --> JF & SE
  EXT --> CF --> GW
  SO & RA & PR --- DB
  QB ==>|egress policy: internet only, no RFC1918| NET
  RT -.->|inbound peer port| QB
  SO & RA & QB & BA & JF --- VOL
```

- **Admin UIs** (Sonarr, Radarr, Prowlarr, Bazarr, qBittorrent, later SABnzbd): LAN-only `<name>.lan` hosts behind the
  **authentik proxy provider** like ESPHome, each app set to `AUTH__METHOD=External`, NetworkPolicy admitting only the
  authentik server pods. App-to-app calls (Seerr -> Sonarr, Sonarr -> qBittorrent) stay inside the namespace by Service
  name with API keys. *Repo change needed:* `TOOL_HOST` in `hack/lint/access.py` only accepts `*.hass.lan`; it becomes `*.lan`.
- **Jellyfin** keeps its own login. LAN: `jellyfin.lan` through the Gateway (HTTPS, internal CA) **or** a dedicated
  LoadBalancer IP on plain HTTP (like `home-assistant-lan`): many TV/phone clients do not trust the internal CA, and direct
  HTTP skips the Envoy hop for high-bitrate direct play. Remote (optional): a public name
  (`jellyfin.ogizhelev.com`, one label) through the Cloudflare tunnel, **but check Cloudflare's terms on proxying video
  before streaming media through the free tunnel**; the safe default is LAN only.
- **Seerr**: LAN `seerr.lan`, optionally public `seerr.ogizhelev.com` (family requests, Jellyfin login). No OIDC upstream, so
  expose it only with its Jellyfin login and rate limiting, or keep it behind the tunnel plus authentik forward-auth.
- Routes come from `access/exposure.yaml` (docs/exposure.md): one entry each; hosts join the `lan-tls` certificate automatically.

**No VPN: what that means and how it is contained.**

- **Namespace stays at the cluster default PodSecurity (`baseline`).** The VPN sidecar (`NET_ADMIN`, `/dev/net/tun`) was the
  only reason for a `privileged` namespace; without it `media-stack` needs no label, and every container declares
  `drop: [ALL]`, non-root, seccomp `RuntimeDefault`, read-only rootfs where the image allows.
- **Exposure:** with torrents, qBittorrent talks to the swarm directly and **your home IP is visible to peers and trackers**.
  Mitigations that do not need a VPN: Usenet as the default path (SABnzbd, TLS to the provider, nothing is shared), torrents
  only from private trackers, encryption "prefer", no UPnP, IPv6 off for the pod unless the router firewalls it.
- **Containment instead of a tunnel (Cilium):** a `CiliumNetworkPolicy` on the qBittorrent pod allows egress to the internet
  and DNS only, **denies all RFC1918 ranges and the cluster CIDRs** (a hostile peer or a bug cannot reach Vault, the API server
  or other VLANs), and allows ingress only from Sonarr/Radarr/Prowlarr/Cleanuparr/authentik (UI) and the forwarded peer port.
- **Inbound peer port (optional, better speeds):** one static TCP+UDP port on the MikroTik, `dst-nat`ed to a dedicated
  LoadBalancer IP (L2 LB-IPAM, like `home-assistant-lan`) of qBittorrent, with a firewall rule limited to that port. Without it
  qBittorrent still works outbound-only (slower, some peers unreachable). The port is fixed in `qBittorrent.conf` from Git.
- **Usenet-only variant:** no inbound port, no home-IP exposure, still hardlink/rename imports; recommended first step.
- No kill switch is needed because there is no tunnel to fall out of. Removed from the earlier draft: gluetun, VPN credentials,
  privileged namespace.


## 7. GitOps: what is declarative, what is not

Everything below lives in the repo as one local Helm chart plus generated Sealed Secrets. "Imperative" means the app stores it
in its own DB/config PVC; those are backed up (config PVCs + CNPG), not re-created from Git.

| Concern | Mechanism | State |
|---|---|---|
| Deployments, Services, PVCs, NetworkPolicies, routes, namespace | Helm chart `media-stack` (Argo CD), routes from `access/exposure.yaml` | declarative |
| Image pins | `values.yaml`, Renovate "Format 1" (`# renovate: depName=` + `tag: "x@sha256:..."`) | declarative |
| API keys of Sonarr/Radarr/Prowlarr/Bazarr/Seerr, qBittorrent password, DB passwords, Usenet provider credentials | `scripts/media-secrets.py` generates once and seals into **one** `SealedSecret` (same pattern as `scripts/authentik-secrets.py`: both sides of every key always match; re-run rotates consistently) | declarative, sealed |
| Sonarr/Radarr/Prowlarr bootstrap | env vars: `SONARR__AUTH__METHOD=External`, `SONARR__AUTH__APIKEY` (from the Secret), `SONARR__SERVER__URLBASE`, `SONARR__SERVER__BINDADDRESS`, `SONARR__POSTGRES__HOST/PORT/USER/PASSWORD/MAINDB/LOGDB`, `SONARR__LOG__LEVEL`, `SONARR__UPDATE__MECHANISM=Docker` (same with `RADARR__`; Prowlarr `PROWLARR__` **[verify]**) | declarative |
| Databases | CloudNativePG cluster `arr-db` (2 instances like `authentik-db`): `sonarr-main/-log`, `radarr-main/-log`, `prowlarr-main/-log`, `seerr`. The arrs do **not** create their databases: CNPG `Database` objects + managed roles with `passwordSecret` do. SQLite on a zvol stays the fallback. | declarative |
| Quality profiles, custom formats (TRaSH), naming, media management (hardlinks), root folders, download client (qBittorrent host/category/credentials via `!env`), delay profiles | **Configarr CronJob** (`ghcr.io/raydak-labs/configarr`), config in a ConfigMap, secrets from the Secret; runs hourly and on every Sync (PostSync hook) | declarative |
| Prowlarr -> Sonarr/Radarr application links, FlareSolverr proxy | PostSync **bootstrap Job** calling the Prowlarr API idempotently (`/api/v1/applications`, `/api/v1/indexerProxy`) | declarative (small script in the chart) |
| Individual **indexers** and tracker credentials | entered once in the Prowlarr UI (credentials are secrets and tracker-specific); app sync pushes them to Sonarr/Radarr | imperative, in the `arr-db`, backed up |
| qBittorrent | `qBittorrent.conf` rendered by an init container: seeded if missing, and the keys Git cares about (save paths, ATM, categories, `WebUI\HostHeaderValidation`, `AuthSubnetWhitelist`, listen port, async IO) are enforced on every start **[verify]** key names | declarative core, rest imperative |
| Jellyfin | `encoding.xml` (NVENC on, transcode path) and `network.xml` seeded by an init container **[verify]**; libraries and users via the setup wizard or API | partly; users/libraries imperative, backed up |
| Seerr | `settings.json` has no documented seeding; complete the wizard once (Jellyfin, Sonarr, Radarr connections), PVC is backed up | imperative |
| Access control | authentik blueprints from `access/access.yaml` (`systems.tools`) + `access/exposure.yaml` | declarative, generated |
| Monitoring | `exportarr` (or app metrics) + ServiceMonitors, qBittorrent exporter, a Grafana dashboard, `hardlink-audit` metric, existing GPU exporter for NVENC load | declarative |
| Backups | config PVCs + `arr-db` into the existing restic flow (`backup-apps`); **not** `/data` | declarative |

Order matters in Argo (sync waves): namespace + storage (`-1`), `arr-db` (`0`), apps (`1`), Configarr/bootstrap hooks (PostSync).

## 8. IO and performance tuning

| # | Tuning | Effect |
|---|---|---|
| T1 | Hardlink import, rename for Usenet, never copy (sections 3/4) | removes the only large avoidable IO |
| T2 | One filesystem + `noatime` + `cache: none` zvol + `fsGroupChangePolicy: OnRootMismatch` | no metadata writes on every read; no multi-TB chown per mount |
| T3 | qBittorrent write pattern: pre-allocate files, async IO threads and disk cache left at defaults to start, **Disk IO type POSIX-compliant** on libtorrent 2 **[verify]**, optional `Keep incomplete torrents in` scratch on `nvme` (one sequential copy on completion instead of random writes on a 64k-volblocksize raidz1; **off by default, measure first**; the hardlink contract is unaffected because the final path stays in `/data/torrents`) | torrenting is the random-write workload; raidz1 HDD with 64k zvol blocks amplifies small writes. Consider 16k `volblocksize` for the new Proxmox storage backing `hdd-media` (applies to new zvols only) |
| T4 | Sonarr/Radarr: disable *Analyse video files* and set *Rescan Series Folder after Refresh* to *After Manual Refresh* **[verify names]** (Configarr `media_management`) | avoids reading every file on every refresh over the HDD pool |
| T5 | Jellyfin: transcode dir = `emptyDir` (node disk), cache and metadata on `nvme` PVCs, library mounted read-only, scheduled (off-peak) chapter-image/trickplay generation instead of during scans, NVENC for transcode, real-time monitor on `/data/media` only | library scans and transcodes do not hit the HDD volume with writes |
| T6 | Databases on Postgres (`arr-db`, `nvme`) instead of SQLite on a sync-heavy zvol | smaller random-write load, CNPG backups/failover |
| T7 | Same-node pods: Cilium same-node path, no cross-node NFS | no network IO between qBittorrent, Sonarr and Jellyfin |
| T8 | Limits/requests per component and `ionice`-style isolation is not available in k8s; qBittorrent gets a lower CPU limit and a rate limit schedule so seeding never starves Jellyfin transcodes and Frigate | predictable interactive latency |

## 9. Repository layout and rollout

```
k8s/apps/media/media-stack/
  application.yaml          # destination namespace media-stack, Prune=false,Delete=false on the PVC
  Chart.yaml  values.yaml   # one block per component: image pin, resources, env, ports, mounts
  templates/                # namespace (default PSS, no privileged label), media-data PVC, per-component Deployment/Service/PVC/
                            # NetworkPolicy, hardlink self-test init, hardlink-audit CronJob, Configarr CronJob,
                            # bootstrap Job, generated httproutes, ServiceMonitors, sealedsecret
  files/configarr.yaml      # profiles/CF/naming/media management/download client
k8s/apps/media/media-db/    # CNPG arr-db (wave 0)
k8s/infra/storage/proxmox-csi/manifests-extra/storageclass-hdd-media.yaml
scripts/media-secrets.py    # seals every key once, consistently
access/exposure.yaml access/access.yaml   # new entries; TOOL_HOST widened to *.lan
```

Rollout (each step one PR; the owner does the Proxmox/ZFS and router steps):

1. **Storage + guard rails**: owner runs the two commands in section 10 (dataset + `pvesm add`); `StorageClass`, namespace, `media-data` PVC, conventions lint (no `subPath`/extra volumes on `media-data`), self-test init and `hardlink-audit` (so the contract exists before any app does).
2. **Core**: `arr-db`, Prowlarr, Sonarr, Radarr, qBittorrent (egress policy, optional forwarded port) and/or SABnzbd, `media-secrets.py`, Configarr, SSO tool entries. Acceptance test: import one file and check `stat -c %h` is 2 and the audit reports 0 copies.
3. **Jellyfin** (NVENC) and **Seerr**, exposure decisions, Bazarr.
4. Cleanuparr, exportarr dashboards, alerts, backups of config PVCs/`arr-db`, FlareSolverr only if an indexer needs it.

## 10. Decisions (taken 2026-12-12)

| # | Decision | Outcome |
|---|---|---|
| D1 | Download path | **Both**: SABnzbd (Usenet) and qBittorrent (torrents, direct, no VPN, Cilium egress containment). Peer-port forwarding on the MikroTik stays optional and is not part of the first rollout |
| D2 | Volume | **500 Gi** to start on `hdd-media` (own Proxmox storage, 16k volblocksize), **xfs**, `noatime`, grown online |
| D3 | Placement | Everything pinned to the GPU node (shared RWO volume + NVENC); NFS only if that becomes a bottleneck |
| D4 | Jellyfin | **LAN only**: `jellyfin.lan` over HTTPS through the Gateway + a dedicated LoadBalancer IP on plain HTTP for TVs/phones. No public exposure |
| D5 | Seerr | **LAN only** (`seerr.lan`); public exposure later as one registry entry |
| D6 | Databases | **Postgres** (`arr-db`, CNPG, 2 instances) for Sonarr, Radarr, Prowlarr, Seerr |
| D7 | Existing library | **Fresh start**, nothing to import |
| D8 | Indexers | **Public**: FlareSolverr (Prowlarr indexer proxy, tag-scoped) is part of the first rollout, Byparr is the drop-in alternative; Cleanuparr from phase 4 (stalled public torrents are common) |
| D9 | Inputs only the owner can supply | Usenet provider + indexer credentials (sealed with `scripts/media-secrets.py`), a free LAN IP for the Jellyfin HTTP LoadBalancer |

Owner steps on the Proxmox host before the volume can bind (step 1 of the rollout; the quota leaves room for ZFS metadata):

```sh
zfs create -p hdd/k8s/prod-media && zfs set quota=560G hdd/k8s/prod-media
pvesm add zfspool hdd-media --pool hdd/k8s/prod-media --content images,rootdir --sparse 1 --blocksize 16k --nodes hp
```

Sources used: TRaSH Guides *Hardlinks and Instant Moves* and *File and Folder Structure*, `link(2)` man page, Servarr wiki
(environment variables, Postgres setup, settings), Prowlarr/Seerr/Jellyfin/qBittorrent/Configarr/Recyclarr release
pages and docs, Proxmox CSI plugin docs, Kubernetes volume docs.
