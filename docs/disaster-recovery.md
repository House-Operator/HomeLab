# Disaster Recovery

How this cluster is backed up and how to rebuild it from scratch (empty Proxmox →
working cluster with every git SealedSecret decryptable).

Provisioning (OpenTofu) and the platform (ArgoCD app-of-apps) are fully codified,
so **infrastructure and configuration come back from git**. DR therefore only needs
to preserve the small bits of **secret/data state** that do *not* live in git.

---

## What is backed up

Two scheduled GitHub Actions on the self-hosted `[self-hosted, homelab]` runner,
both encrypting to the Cloudflare R2 bucket `house-operator` with **restic**
(separate repos, 7-daily / 4-weekly retention — tiny, well within R2's free tier):

| Workflow | restic repo | Artifacts |
|---|---|---|
| `.github/workflows/backup-cluster.yaml` | `restic-cluster` | Sealed Secrets controller **private key**; **Vault raft snapshot**; **Talos etcd snapshot** |
| `.github/workflows/backup-apps.yaml` | `restic-apps` | **zigbee2mqtt** `/app/data` (no-re-pair state); **mosquitto** `/mosquitto/data` |

No large/regenerable data is backed up (see the loss table).

## Data-loss analysis — what survives a scratch install

| State | Lives in | Outcome |
|---|---|---|
| Manifests, Helm values, routes, Grafana dashboards (ConfigMaps) | git | ✅ GitOps re-sync |
| App secrets/configs: Frigate `config`+`credentials`, Threadfin `sealed-settings`, lpr, bulsatcom, noip, mosquitto passwd, dex, cloudflared, external-dns, grafana admin/oidc, pve-exporter, ghcr-pull, proxmox-csi, nebula-sync, uptimerobot | git SealedSecrets | ✅ — **iff** the sealed-secrets key is restored |
| Sealed Secrets controller key | cluster + `restic-cluster` + offline bundle | 🟢 restored; **without it all the above are lost** |
| Vault KV (Proxmox, tofu passphrase, R2, GitHub App, restic pw) | Vault PVC + `restic-cluster` (raft snapshot) | 🟢 restored; unseal keys in git `vault-init` |
| Full k8s object store | etcd + `restic-cluster` | 🟢 etcd snapshot (fast path) or GitOps re-sync |
| zigbee2mqtt data (`database.db`, `coordinator_backup.json`, `configuration.yaml` network_key) | PVC only (not git) + `restic-apps` | 🟢 restored → **no re-pair** |
| mosquitto persistence | PVC + `restic-apps` | 🟢 restored (low value) |
| Frigate recordings / event DB / model_cache | PVC | ❌ lost/regenerates (config.yaml is a git SealedSecret → ✅) |
| Prometheus TSDB | PVC | ❌ lost (accepted) |
| Grafana local DB (users/ad-hoc dashboards) | PVC | ❌ lost; provisioned dashboards return from git |
| Threadfin cache/EPG | PVC | ❌ regenerates; settings return from git |

**Accepted loss:** Frigate recordings & history, Prometheus history, Grafana ad-hoc state, Threadfin cache.

---

## The offline recovery bundle (break-glass root of trust)

Produced by `scripts/dr-bundle.sh`, encrypted, stored on **offline media / password
manager — NEVER under OneDrive, NEVER committed**. It holds the irreducible secrets
you need *before* an in-cluster Vault exists:

- Sealed Secrets controller private key
- Vault unseal keys 1–5 + root token (`vault-init`)
- tofu state passphrase · R2 creds · restic password
- Proxmox API token + SSH key · GitHub App id/installation/private key

Refresh after any secret/key rotation and on a quarterly review.

## Vault KV keys (engine `house-operator`)
`proxmox/hp` (provider_api_token, host, ssh_private_key) · `tofu` (state_passphrase) ·
`github-app` (app_id, installation_id, private_key) · `r2` (s3_api, bucket,
access_key_id, secret_access_key) · **`restic` (password)** ← set once:
```sh
vault kv put house-operator/restic password="$(openssl rand -base64 32)"
```
(Then copy that password into the offline bundle.)

---

## Full recovery runbook (empty Proxmox → cluster)

Vault is down during full DR, so the normal Vault-backed workflows can't run — use
the **break-glass** path that sources every secret from the decrypted bundle.

1. Proxmox host up; runner reachable (VLAN4/6, vault.lan later). Decrypt the bundle
   to a local, **non-OneDrive** dir: `age -d dr-bundle-*.age | tar xzf - -C ~/dr/bundle`.
2. Run `TF_STATE_DIR=~/dr/tfstate scripts/dr-cold-start.sh ~/dr/bundle`. This:
   restores tofu state from R2 → `tofu apply` (re-provisions Talos; PKI from state) →
   installs Cilium + Argo CD → repo access via the bundle's GitHub App →
   **applies the Sealed Secrets key from the bundle** → applies `project.yaml`/`root.yaml`.
3. Argo CD syncs. The controller (holding the restored key) decrypts `vault-init`;
   Vault starts; `unseal.yaml` unseals it with the restored keys; `configure-auth.yaml`
   re-wires OIDC/policies.
4. **If Vault KV was lost** (fresh PVC): restore the raft snapshot —
   ```sh
   restic -r s3:$R2_S3_API/$R2_BUCKET/restic-cluster restore latest --tag vault-raft --target ~/dr/r
   VAULT_ADDR=http://vault.lan vault operator raft snapshot restore ~/dr/r/**/vault-raft.snap
   ```
   then unseal with the bundle's keys.
5. **Zigbee no-re-pair** — after the zigbee2mqtt app syncs (fresh empty PVC), seed the
   data **before** z2m starts. The existing `wait-for-data` initContainer blocks on
   `/app/data/database.db`, which enforces the ordering:
   ```sh
   restic -r s3:$R2_S3_API/$R2_BUCKET/restic-apps dump latest --tag zigbee2mqtt zigbee2mqtt-data.tar \
     | kubectl -n zigbee2mqtt exec -i deploy/zigbee2mqtt -c zigbee2mqtt -- tar xf - -C /app/data
   ```
   (Same for mosquitto `/mosquitto/data`.) The coordinator reconnects with the original
   network key → devices stay paired.
6. (Optional fast path) full etcd restore instead of pure GitOps re-sync:
   `restic -r …/restic-cluster restore latest --tag talos-etcd` →
   `talosctl bootstrap --recover-from=<snap>` on the control-plane.

Once Vault is back, revert to the normal `bootstrap` / `tofu-apply` workflows.

> **Cluster-only rebuild** (Vault KV intact, e.g. you re-ran `tofu apply` on a wiped
> cluster): the normal `bootstrap` workflow now restores the sealed-secrets key
> automatically from `restic-cluster` before the controller starts — no bundle needed.

---

## Verification
```sh
# roles/policies
vault read auth/github-actions/role/house-operator-backup   # policies: house-operator-ci, vault-snapshot
# backups present
restic -r s3:$R2_S3_API/$R2_BUCKET/restic-cluster snapshots --tag dr   # 3 artifacts
restic -r s3:$R2_S3_API/$R2_BUCKET/restic-apps    snapshots --tag app  # zigbee2mqtt + mosquitto
restic -r …/restic-apps dump latest --tag zigbee2mqtt zigbee2mqtt-data.tar | tar tf - | grep -E 'database.db|coordinator_backup.json|configuration.yaml'
# post-recovery
kubectl -n vault get secret vault-init         # decrypts => sealed-secrets key correct
kubectl -n argocd get applications             # Synced/Healthy
```
Logs from both workflows redact IPv4 and never echo secrets; plaintext artifacts
(etcd snapshot, sealed-secrets key) exist only transiently under `umask 077` with a
`trap rm -rf EXIT`, and in the restic repos they are encrypted at rest.
