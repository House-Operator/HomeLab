# homelab-backup

The nightly backups, run by `backup-apps.yaml` / `backup-cluster.yaml` on the self-hosted runner:

```sh
uv sync --locked --no-dev --package homelab-backup
uv run --no-sync --package homelab-backup homelab-backup apps      # zigbee2mqtt (API) -> restic-apps
uv run --no-sync --package homelab-backup homelab-backup cluster   # sealed-secrets key (from Vault KV), Vault raft, Talos etcd -> restic-cluster
```

Both need a GitHub Actions job with `id-token: write`; they cannot be run from a laptop (by design:
the Vault roles are bound to the workflow file on `main`).

## What a run does

0. After the Vault login it takes the shared HomeLab lock in R2 (the same one tofu-apply,
   cluster-upgrade and the bootstrap tool use) and waits up to 5 minutes for it; the lock is released
   before the Vault token is revoked, on success, error and SIGTERM.

1. Logs in to Vault (`https://vault.lan`, verified against the internal CA `ci/internal-ca.crt`) with the job's OIDC token (no `vault-action`, so nothing
   passes through step outputs or `GITHUB_ENV`).
2. Reads only what the job needs from KV `house-operator/`: `r2` and `restic`; for `cluster` also
   `talos-backup` and the `k8s-secrets/kube-system/sealed-secrets-key*` entries (the Vault policy allows
   exactly that prefix, not the other secrets copied from kube-system).
3. `apps` (no Kubernetes access): connects to Zigbee2MQTT's frontend websocket (`wss://zigbee2mqtt.lan/api`),
   sends `bridge/request/backup` and gets a base64 zip of the data folder (it first forces a fresh coordinator
   backup). The zip is validated (must contain `database.db`) and streamed into `restic backup --stdin`
   as `zigbee2mqtt-backup.zip` (tags `app,zigbee2mqtt`). Mosquitto is not backed up: it has no backup API and
   holds only retained messages that its clients republish.
4. `cluster` (no Kubernetes access either): rebuilds the sealed-secrets key Secrets (`tls.crt`/`tls.key`, plain
   or base64 in KV) as the Secret List the restore side applies; fetches the Vault raft snapshot over
   `GET /v1/sys/storage/raft/snapshot`; takes the Talos etcd snapshot with a client cert that has only the
   `os:etcd:backup` role. Tags `dr,sealed-secrets-key|vault-raft|talos-etcd`.
5. On success, error, SIGTERM or SIGINT: **revokes the Vault token** and shreds the 0700 work directory.

The restic repositories and tags are unchanged. The restore side (`house-operator`'s `appdata` phase)
turns the Zigbee2MQTT zip into a tar for the data volume and skips `configuration.yaml`, `secret.yaml`
and `automations.yaml` (mounted from git); older tar snapshots still restore.

**Trade-off:** the Zigbee2MQTT route is plain HTTP on the LAN, so the zip (including the Zigbee network key)
crosses the LAN unencrypted from VLAN 4 to the runner on VLAN 6. Setting `frontend.auth_token` and putting
the route behind TLS are possible follow-ups.

## Credentials hygiene

Same rules as `house-operator` (it shares `proc`, `redact`, `state`): secrets reach children only
through the per-call environment, never argv; children get an allow-listed environment (the OIDC
request token is not inherited); every log line is scrubbed (registered secrets, IPv4, MAC); no
tracebacks; core dumps off; umask 077.

## One-time setup

```sh
# the etcd role cert (needs your admin talosconfig); rotate yearly.
# `config new` accepts exactly one node, so pass the control-plane VIP (tofu/clusters/prod/talos_cluster.auto.tfvars) explicitly.
VIP=10.10.4.16
talosctl config new --roles os:etcd:backup --crt-ttl 8760h -n "$VIP" -e "$VIP" talos-backup.yaml
vault kv put house-operator/talos-backup talosconfig=@talos-backup.yaml
shred -u talos-backup.yaml
```

The sealed-secrets keys must be in KV (`house-operator/k8s-secrets/kube-system/sealed-secrets-key*`).
The controller adds a **new key every 30 days**, so after each rotation copy it into KV by hand (the
backup logs a `::warning::` when the newest key in KV is older than 35 days):

```sh
kubectl -n kube-system get secret -l sealedsecrets.bitnami.com/sealed-secrets-key -o json \
  | jq -c '.items[] | {n: .metadata.name, d: {"tls.crt": (.data["tls.crt"]|@base64d), "tls.key": (.data["tls.key"]|@base64d)}}' \
  | while read -r row; do
      name=$(jq -r .n <<<"$row")
      jq -c .d <<<"$row" | vault kv put "house-operator/k8s-secrets/kube-system/$name" -
    done
```
(The values go over stdin, never argv. Re-running is safe: it rewrites the same entries.)
The Vault roles are declarative (`k8s/apps/security/vault/manifests/configure-auth.yaml`).
