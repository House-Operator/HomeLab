# Home Assistant (namespace `haos`)

Home Assistant **Container** (no Supervisor) with an optional code-server sidecar, a pinned LAN
LoadBalancer IP and a CloudNativePG recorder database. ESPHome and MQTT Explorer are sibling units in
the same namespace. All images and tunables are in `values.yaml`.

`/config` is **not** in Git: the whole directory lives on the `home-assistant-config` PVC and is
backed up with restic. Git owns the infrastructure around it.

## State of the rollout

The recorder database is declared (`database.enabled: true`, fresh, no import). Nothing here touches the running
HAOS instance (VM 106 on `pve`).

## The database (CloudNativePG, starts fresh)

`home-assistant-db` is a new, empty PostgreSQL 17 database; Home Assistant creates its schema on first
start. The old recorder history stays on the old instance (nothing is imported). Credentials are SealedSecrets,
nothing is generated at runtime:

| Secret | Keys | Used by |
|---|---|---|
| `home-assistant-db-app` | `username`, `password` (basic-auth) | CNPG owner role of the database; Home Assistant's `HA_DB_URL` |

1. `scripts/seal-haos-secrets.sh` generates and seals it (nothing on disk/argv in plaintext); commit the
   file it writes into `templates/` **before** merging a change that enables the database.
2. CloudNativePG creates the Cluster and serves it at `home-assistant-db-rw:5432`. Check `kubectl -n haos get cluster`.
3. Home Assistant gets `HA_DB_URL`; the migrated `configuration.yaml` uses `recorder: {db_url: !env_var HA_DB_URL}`.

Optional (off): `database.import.enabled: true` imports the old `homeassistant_db` once from the Postgres LXC at
Cluster creation (`HAOS_IMPORT=1 scripts/seal-haos-secrets.sh` also seals the LXC credentials). The import only
runs when the Cluster is created.

## Cutover (manual, in a quiet window)

1. On HAOS: `ha core stop` (the VM stays up as the rollback). **Never run two Home Assistants against the
   same MQTT broker / ESPHome devices / Telegram / Alexa.**
2. (No database step: the recorder database is fresh.)
3. Copy the old config into the PVC **before the first start** (HA must not run onboarding): a full backup
   without the database, or `/mnt/data/supervisor/homeassistant` from the VM, extracted into the PVC
   through a temporary pod.
4. Edit the copied config: `recorder.db_url: !env_var HA_DB_URL`; drop the `hassio` / Google Drive Backup
   entries; verify the MQTT entry; add the reverse-proxy block (without it `hass.lan` and the apex return `400 Bad Request`):
   `http: {use_x_forwarded_for: true, trusted_proxies: [10.244.0.0/16, 10.10.4.0/24]}` (pod CIDR = Cilium Gateway envoy, node range).
5. `replicas: 1`; verify on `https://hass.lan` (plain `http://hass.lan` redirects to it) and `http://10.10.4.63:8123` (the LoadBalancer IP, plain HTTP).
6. The public apex (`ogizhelev.com`) is served by the `home-assistant` route (`access/exposure.yaml`, `public: ogizhelev.com` on the
   Gateway's `https-apex` listener); the old proxy to the HAOS VM (`temp-network/manifests/homeassistant.yaml`) is gone. Point the
   companion apps' internal URL at the new address.

Rollback: scale to 0, revert the route, `ha core start` on HAOS. Keep VM 106 and the old database for ~2 weeks.

## Networking note

The pod uses the normal pod network (decision recorded in the migration plan). mDNS/SSDP/DHCP discovery of
*new* devices, Cast discovery and Wake-on-LAN broadcasts may not work; every existing integration is
configured by static IP. Fallback if needed: `hostNetwork` on a pinned worker in a privileged namespace
(the `frigate` namespace shows the pattern).

## code-server

The sidecar has **no login of its own**. It is reached at `https://code.hass.lan/` through authentik's proxy provider
(`k8s/apps/auth/authentik`, admins only), and `templates/networkpolicy.yaml` lets only the authentik server pods reach port 8443.
