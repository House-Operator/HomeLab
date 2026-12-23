# Stremio

The Stremio **streaming server** (`stremio/server`: torrent engine + ffmpeg) in namespace `stremio`, LAN only at
`https://stremio.lan` (shared Gateway, internal CA; entry in `access/exposure.yaml`). The player UI is not in the cluster:
use the Stremio app or `web.stremio.com` and point it at the server.

Torrents are fetched from the node's home IP (the media stack has no VPN either).

## What is configured automatically

`stremio-bootstrap` (`files/stremio_bootstrap.py`, tested in `hack/lint/tests/test_stremio.py`) runs right after every sync of this app
(Argo PostSync hook) and every 20 minutes as a drift check. Idempotent: a converged run writes nothing.

| Where | What | From |
|---|---|---|
| Streaming server | torrent engine limits, 10 GiB stream cache on the nvme volume, remote HTTPS / local addon / proxying off | `server.settings` in `values.yaml`, through the server's own `/settings` API |
| Stremio **account** | addons: Cinemeta, OpenSubtitles v3, **Torrentio** (providers, Bulgarian first, sort by seeders, no cam/screener/unknown quality, 4 streams per quality) | `addons` in `values.yaml` |

Addons live in the Stremio account, not on the server, so the account part needs the account. Addons you installed yourself stay; an
addon already installed under another URL with the same id (Torrentio with a different configuration) is replaced in place. The
bootstrap logs in, changes the addon list, verifies it and logs out again on every run.

## One-time steps (owner)

1. **Seal the account** (hidden prompts, nothing in plaintext; use a separate Stremio account if you prefer to keep your own out):

   ```sh
   scripts/seal-stremio-account.py      # writes k8s/apps/media/stremio/templates/stremio-account.sealedsecret.yaml
   ```

   Commit that file. Without it only the server part runs (the log says so); addons are then added by hand in the app.
2. **Point each device at the server** (Stremio keeps this per device, it cannot be set from here): *Settings > Streaming > Streaming
   Server URL*.
   - TVs, phones, boxes (do not trust the internal CA): **`http://10.10.4.65:11470`** (`lan.loadBalancerIP`, a Cilium LB-IPAM address,
     plain HTTP on the LAN like `jellyfin-lan`). Default of the apps is the bundled `http://127.0.0.1:11470`, which torrents and transcodes
     on the device itself; the cluster server does that instead.
   - Browsers: `https://stremio.lan` (the browser must trust the internal CA, `ci/internal-ca.crt`); `web.stremio.com` can only call
     an https server (or `http://localhost`).

## Operations

```sh
kubectl -n stremio get pods,cronjob,job
kubectl -n stremio logs job/stremio-bootstrap-sync        # what the last sync changed
kubectl -n stremio create job --from=cronjob/stremio-bootstrap stremio-now   # run it now
```

Changing the Torrentio configuration (`addons.torrentio` in `values.yaml`) re-installs it on the next run. The streaming cache
(`data.size`, `server.settings.cacheSize`) needs a larger volume before a larger cache.
