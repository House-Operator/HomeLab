# media-stack — Jellyfin + the *arr apps

Design, options and decisions: [`docs/media-architecture.md`](../../../../docs/media-architecture.md).

This chart is the foundation every media app is added to. Today it holds the foundation and the indexer/library managers:

| Template | What |
|---|---|
| `namespace.yaml` | `media-stack`, PodSecurity `baseline` enforced (no privileged namespace, no VPN) |
| `pvc-media.yaml` | **`media-data`**: the ONE volume for downloads and library (`hdd-media`, 500 Gi, RWO, xfs) |
| `cronjob-selftest.yaml` | hourly: creates the folder layout and proves `torrents/` -> `media/` can hardlink (one mount, one device, link count 2) |
| `cronjob-audit.yaml` | daily: finds files that were **copied** instead of hardlinked (same size, link count 1 in both trees); fails => alert |
| `prometheusrule.yaml` | `MediaImportCopiedFiles`, `MediaHardlinkSelfTestFailing` |
| `networkpolicy-default-deny.yaml` | default deny ingress; components add their own allow policies |
| `arr-db.yaml`, `networkpolicy-arr-db.yaml`, `arr-*.sealedsecret.yaml` | Postgres (CloudNativePG `arr-db`) for the arrs + their random sealed secrets (`scripts/media-secrets.py`) |
| `arr.yaml` | **Prowlarr, Sonarr, Radarr**: one template over `arr` in `values.yaml` (config PVC on `nvme`, Service, Deployment, NetworkPolicy) |
| `flaresolverr.yaml` | Cloudflare challenge solver for Prowlarr's public indexers (only Prowlarr may call it) |
| `httproute-*.yaml` | **generated** (`python3 -I hack/lint/exposure.py`): `prowlarr.lan`, `sonarr.lan`, `radarr.lan` behind the authentik login |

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

## Rules for adding a component (enforced by `hack/lint/tests/test_media_stack.py`)

- Mount the claim `media-data` **whole**, at `media.mountPath` (`/data`), **never with `subPath`** and never a second volume below `/data`:
  separate mounts make `link(2)` fail with `EXDEV` and Sonarr/Radarr silently copy.
- Use the helpers in `templates/_helpers.tpl` (`media-stack.podSpec`, `containerSecurity`, `volume`, `volumeMount`): same
  uid/gid/umask (`identity` in values; `fs.protected_hardlinks=1` on the nodes), `fsGroupChangePolicy: OnRootMismatch`, pinned to the
  node that holds the volume (the GPU node), hardened containers.
- Sonarr/Radarr paths must equal qBittorrent's (`/data/torrents/<category>`): no Remote Path Mapping.

## Owner one-offs

- Proxmox storage `hdd-media` (dataset `hdd/k8s/prod-media`, 16k volblocksize, quota 560G) — see
  `k8s/infra/storage/proxmox-csi/manifests-extra/storageclass-hdd-media.yaml`.
- Growing the volume: raise the zfs quota first, then `media.size` in `values.yaml`.
- Run the self-test right after the first sync: `kubectl -n media-stack create job --from=cronjob/media-selftest selftest-now`.
