# homelab-backup

The nightly backups, run by `backup-apps.yaml` / `backup-cluster.yaml` on the self-hosted runner:

```sh
uv sync --locked --no-dev --package homelab-backup
uv run --no-sync --package homelab-backup homelab-backup apps      # zigbee2mqtt (API) -> restic-apps
uv run --no-sync --package homelab-backup homelab-backup cluster   # sealed-secrets key, Vault raft, Talos etcd -> restic-cluster
```

Both need a GitHub Actions job with `id-token: write`; they cannot be run from a laptop (by design:
the Vault roles are bound to the workflow file on `main`).

## What a run does

1. Logs in to Vault (`http://vault.lan`) with the job's OIDC token (no `vault-action`, so nothing
   passes through step outputs or `GITHUB_ENV`).
2. Reads only what the job needs from KV `house-operator/`: `r2` and `restic`; for `cluster` also
   `k8s-api` (public cluster CA) and `talos-backup`.
3. `apps` (no Kubernetes access): connects to Zigbee2MQTT's frontend websocket (`ws://zigbee2mqtt.lan/api`),
   sends `bridge/request/backup` and gets a base64 zip of the data folder (it first forces a fresh coordinator
   backup). The zip is validated (must contain `database.db`) and streamed into `restic backup --stdin`
   as `zigbee2mqtt-backup.zip` (tags `app,zigbee2mqtt`). Mosquitto is not backed up: it has no backup API and
   holds only retained messages that its clients republish.
4. `cluster`: asks Vault's **Kubernetes secrets engine** for a throw-away ServiceAccount (`backup-cluster`:
   `get/list secrets` in `kube-system`; Vault creates the account + RoleBinding per job) and writes a 0600
   kubeconfig to export the sealed-secrets key; fetches the Vault raft snapshot over
   `GET /v1/sys/storage/raft/snapshot`; takes the Talos etcd snapshot with a client cert that has only the
   `os:etcd:backup` role. Tags `dr,sealed-secrets-key|vault-raft|talos-etcd`.
5. On success, error, SIGTERM or SIGINT: **revokes the Vault token** (Vault then deletes the
   ServiceAccount, so the Kubernetes token stops working at once) and shreds the 0700 work directory.

The restic repositories and tags are unchanged. The restore side (`homelab-bootstrap`'s `appdata` phase)
turns the Zigbee2MQTT zip into a tar for the data volume and skips `configuration.yaml`, `secret.yaml`
and `automations.yaml` (mounted from git); older tar snapshots still restore.

**Trade-off:** the Zigbee2MQTT route is plain HTTP on the LAN, so the zip (including the Zigbee network key)
crosses the LAN unencrypted from VLAN 4 to the runner on VLAN 6. Setting `frontend.auth_token` and putting
the route behind TLS are possible follow-ups.

## Credentials hygiene

Same rules as `homelab-bootstrap` (it shares `proc`, `redact`, `state`): secrets reach children only
through the per-call environment, never argv; children get an allow-listed environment (the OIDC
request token is not inherited); every log line is scrubbed (registered secrets, IPv4, MAC); no
tracebacks; core dumps off; umask 077.

## One-time setup

The etcd role cert is created by hand (it needs your admin talosconfig):

```sh
talosctl config new --roles os:etcd:backup --crt-ttl 8760h talos-backup.yaml
vault kv put house-operator/talos-backup talosconfig=@talos-backup.yaml
shred -u talos-backup.yaml     # rotate yearly
```
The Vault engine, roles and RBAC are declarative (`k8s/apps/security/vault/manifests/configure-auth.yaml`,
`.../backup-cluster.rbac.yaml`, `k8s/apps/home/zigbee2mqtt/manifests/backup-apps.rbac.yaml`).
