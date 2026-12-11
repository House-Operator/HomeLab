# Home Assistant (namespace `haos`)

Home Assistant **Container** (no Supervisor) with an optional code-server sidecar, a pinned LAN
LoadBalancer IP and a CloudNativePG recorder database. ESPHome and MQTT Explorer are sibling units in
the same namespace. All images and tunables are in `values.yaml`.

`/config` is **not** in Git: the whole directory lives on the `home-assistant-config` PVC and is
backed up with restic. Git owns the infrastructure around it.

## State of the rollout

`replicas: 0` and `database.enabled: false` until the steps below are done. Nothing here touches the
running HAOS instance (VM 106 on `pve`).

## Enabling the database (import from the old Postgres LXC)

1. `scripts/seal-haos-secrets.sh` (asks for the password of role `haos` on LXC `postgre`, generates the
   code-server password, writes two SealedSecrets into `templates/`). Commit them.
2. Set `database.enabled: true`, `database.import.enabled: true` (and `codeServer.enabled: true`).
3. CloudNativePG creates `home-assistant-db`, imports `homeassistant_db` once (pg_dump | pg_restore), and
   publishes the secret `home-assistant-db-app` (key `uri`). Check `kubectl -n haos get cluster`.
   The import only runs when the Cluster is **created**: to re-import (e.g. right before the cutover),
   delete the Cluster and its PVCs (the app is `Prune=false`), Argo recreates and re-imports.

## Cutover (manual, in a quiet window)

1. On HAOS: `ha core stop` (the VM stays up as the rollback). **Never run two Home Assistants against the
   same MQTT broker / ESPHome devices / Telegram / Alexa.**
2. Re-import the database (above) so the last states are included.
3. Copy the old config into the PVC **before the first start** (HA must not run onboarding): a full backup
   without the database, or `/mnt/data/supervisor/homeassistant` from the VM, extracted into the PVC
   through a temporary pod.
4. Edit the copied config: `recorder.db_url: !env_var HA_DB_URL`; drop the `hassio` / Google Drive Backup
   entries; verify the MQTT entry; add
   `http: {use_x_forwarded_for: true, trusted_proxies: [<Cilium Gateway / node range>]}` for the reverse proxy.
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
