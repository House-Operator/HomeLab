# media-stack — Jellyfin + the *arr apps (foundation)

Design, options and decisions: [`docs/media-architecture.md`](../../../../docs/media-architecture.md).

This chart is the foundation every media app is added to. Today it holds:

| Template | What |
|---|---|
| `namespace.yaml` | `media-stack`, PodSecurity `baseline` enforced (no privileged namespace, no VPN) |
| `pvc-media.yaml` | **`media-data`**: the ONE volume for downloads and library (`hdd-media`, 500 Gi, RWO, xfs) |
| `cronjob-selftest.yaml` | hourly: creates the folder layout and proves `torrents/` -> `media/` can hardlink (one mount, one device, link count 2) |
| `cronjob-audit.yaml` | daily: finds files that were **copied** instead of hardlinked (same size, link count 1 in both trees); fails => alert |
| `prometheusrule.yaml` | `MediaImportCopiedFiles`, `MediaHardlinkSelfTestFailing` |
| `networkpolicy-default-deny.yaml` | default deny ingress; components add their own allow policies |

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
