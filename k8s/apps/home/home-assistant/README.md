# Home Assistant (namespace `haos`)

Home Assistant **Container** (no Supervisor) with an optional code-server sidecar, a pinned LAN
LoadBalancer IP and a CloudNativePG recorder database. ESPHome and MQTT Explorer are sibling units in
the same namespace. All images and tunables are in `values.yaml`.

`/config` is **not** in Git: the whole directory lives on the `home-assistant-config` PVC and is
backed up with restic. Git owns the infrastructure around it.

## State of the rollout

The recorder database is declared (`database.enabled: true`, import on). Nothing here touches the running
HAOS instance (VM 106 on `pve`).

## The database (CloudNativePG, imported from the old Postgres LXC)

All credentials are SealedSecrets, nothing is generated at runtime:

| Secret | Keys | Used by |
|---|---|---|
| `home-assistant-db-app` | `username`, `password` (basic-auth) | CNPG owner role of the new database; Home Assistant's `HA_DB_URL` |
| `home-assistant-db-import` | `username`, `password` | CNPG, **once**, to read `homeassistant_db` from the LXC (`10.10.4.3`) |
| `home-assistant-code-server` | `PASSWORD` | code-server sidecar (only when `codeServer.enabled`) |

1. `scripts/seal-haos-secrets.sh` (asks for the password of role `haos` on the LXC, generates the other two,
   writes `templates/{db-app,db-import,code-server}.sealedsecret.yaml`). Commit them **before** merging.
2. CloudNativePG creates `home-assistant-db`, imports `homeassistant_db` once (pg_dump | pg_restore) and
   serves it at `home-assistant-db-rw:5432`. Check `kubectl -n haos get cluster`.
   The import only runs when the Cluster is **created**: to re-import (right before the cutover), delete the
   Cluster and its PVCs (the app is `Prune=false`), Argo recreates and re-imports.
3. Home Assistant gets `HA_DB_URL`; the migrated `configuration.yaml` uses `recorder: {db_url: !env_var HA_DB_URL}`.

## Cutover (manual, in a quiet window)

1. On HAOS: `ha core stop` (the VM stays up as the rollback). **Never run two Home Assistants against the
   same MQTT broker / ESPHome devices / Telegram / Alexa.**
2. Re-import the database (above) so the last states are included.
3. Copy the old config into the PVC **before the first start** (HA must not run onboarding): a full backup
   without the database, or `/mnt/data/supervisor/homeassistant` from the VM, extracted into the PVC
   through a temporary pod.
4. Edit the copied config: `recorder.db_url: !env_var HA_DB_URL`; drop the `hassio` / Google Drive Backup
   entries; verify the MQTT entry; add the reverse-proxy block (without it `hass.lan` and the apex return `400 Bad Request`):
   `http: {use_x_forwarded_for: true, trusted_proxies: [10.244.0.0/16, 10.10.4.0/24]}` (pod CIDR = Cilium Gateway envoy, node range).
5. `replicas: 1`; verify on `http://hass.lan` and `http://10.10.4.63:8123`.
6. Move the public apex route to the `home-assistant` Service and delete
   `k8s/infra/network/temp-network/manifests/homeassistant.yaml`; point the companion apps' internal URL at
   the new address.

Rollback: scale to 0, revert the route, `ha core start` on HAOS. Keep VM 106 and the old database for ~2 weeks.

## Networking note

The pod uses the normal pod network (decision recorded in the migration plan). mDNS/SSDP/DHCP discovery of
*new* devices, Cast discovery and Wake-on-LAN broadcasts may not work; every existing integration is
configured by static IP. Fallback if needed: `hostNetwork` on a pinned worker in a privileged namespace
(the `frigate` namespace shows the pattern).
