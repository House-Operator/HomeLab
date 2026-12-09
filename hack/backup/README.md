# homelab-backup

The nightly backups, run by `backup-apps.yaml` / `backup-cluster.yaml` on the self-hosted runner:

```sh
uv sync --locked --no-dev --package homelab-backup
uv run --no-sync --package homelab-backup homelab-backup apps      # zigbee2mqtt + mosquitto -> restic-apps
uv run --no-sync --package homelab-backup homelab-backup cluster   # sealed-secrets key, Vault raft, Talos etcd -> restic-cluster
```

Both need a GitHub Actions job with `id-token: write`; they cannot be run from a laptop (by design:
the Vault roles are bound to the workflow file on `main`).

## What a run does

1. Logs in to Vault (`http://vault.lan`) with the job's OIDC token (no `vault-action`, so nothing
   passes through step outputs or `GITHUB_ENV`).
2. Reads only what the job needs from KV `house-operator/`: `r2`, `restic`, `k8s-api` (public cluster CA)
   and, for `cluster`, `talos-backup`.
3. Asks Vault's **Kubernetes secrets engine** for a throw-away ServiceAccount token and writes a
   0600 kubeconfig: `backup-apps` (`pods/exec` in `zigbee2mqtt`) or `backup-cluster` (`get/list secrets`
   in `kube-system`). Vault creates the ServiceAccount + RoleBinding per job.
4. `apps`: `kubectl exec ... tar cf -` streamed into `restic backup --stdin` (no plaintext on disk;
   a failed stream removes the truncated snapshot). `cluster`: sealed-secrets key via kubectl, Vault raft
   snapshot over `GET /v1/sys/storage/raft/snapshot`, Talos etcd snapshot with a client cert that has
   only the `os:etcd:backup` role.
5. On success, error, SIGTERM or SIGINT: **revokes the Vault token** (Vault then deletes the
   ServiceAccount, so the Kubernetes token stops working at once) and shreds the 0700 work directory.

The restic repositories, tags (`app,<name>` / `dr,<artifact>`) and file names are unchanged, so the
restore side (`homelab-bootstrap`'s `appdata` and platform phases, `docs/disaster-recovery.md`) keeps working.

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
