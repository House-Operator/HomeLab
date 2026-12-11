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
| `.github/workflows/backup-apps.yaml` | `restic-apps` | **zigbee2mqtt** data folder as Zigbee2MQTT's own backup zip, fetched through its API (no-re-pair state); Mosquitto is no longer backed up (retained messages only, republished by its clients) |

Both workflows are thin wrappers around the Python tool `hack/backup` (`homelab-backup apps|cluster`, see its README) and use **no Kubernetes credential and no tofu state**. `apps` asks Zigbee2MQTT for its own backup over its websocket API. `cluster` copies the sealed-secrets private keys from Vault KV (`house-operator/k8s-secrets/kube-system/sealed-secrets-key*`) into restic — the independent copy a cold start needs *before* Vault can be unsealed — fetches the Vault snapshot over Vault's HTTP API, and takes the etcd snapshot with a Talos client cert limited to `os:etcd:backup`. The controller rotates its key every 30 days, so the KV copy is refreshed by hand after each rotation (command in `hack/backup/README.md`); the backup warns when the newest key in KV is older than 35 days.

No large/regenerable data is backed up (see the loss table).

## Data-loss analysis — what survives a scratch install

| State | Lives in | Outcome |
|---|---|---|
| Manifests, Helm values, routes, Grafana dashboards (ConfigMaps) | git | ✅ GitOps re-sync |
| App secrets/configs: Frigate `config`+`credentials`, Threadfin `sealed-settings`, lpr, bulsatcom, noip, mosquitto passwd, authentik (+ its OIDC client secrets), cloudflared, external-dns, grafana admin/oidc, pve-exporter, ghcr-pull, proxmox-csi, nebula-sync, uptimerobot | git SealedSecrets | ✅ — **iff** the sealed-secrets key is restored |
| Sealed Secrets controller key | cluster + `restic-cluster` + offline bundle | 🟢 restored; **without it all the above are lost** |
| Vault KV (Proxmox, tofu passphrase, R2, GitHub App, restic pw) | Vault PVC + `restic-cluster` (raft snapshot) | 🟢 restored; unseal keys in git `vault-init` |
| Full k8s object store | etcd + `restic-cluster` | 🟢 etcd snapshot (fast path) or GitOps re-sync |
| zigbee2mqtt data (`database.db`, `coordinator_backup.json`, `configuration.yaml` network_key) | PVC only (not git) + `restic-apps` | 🟢 restored → **no re-pair** |
| mosquitto persistence (retained messages) | PVC only; **not backed up** since the API-based `backup-apps` | ➖ repopulated by Zigbee2MQTT / Home Assistant / Frigate (older `restic-apps` snapshots are still restored if present) |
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

Vault is down during full DR, so the Vault-backed workflows cannot run. The **operator-run
bootstrap tool** (`hack/bootstrap`, see its README) replaces the old break-glass script: it needs
only one GPG-encrypted input file (R2 + restic credentials, the tofu state passphrase, Proxmox SSH,
the GitHub App, the runner's network settings) and pulls everything else from the R2 backups.

1. Install Proxmox; have the offline copy of `secrets.yaml.gpg` on the operator machine
   (a local, **non-OneDrive** disk; no plaintext copy is ever written). No file yet?
   `uv run --package homelab-bootstrap house-operator secrets init secrets.yaml.gpg` builds and encrypts one.
2. `uv run --package homelab-bootstrap house-operator run secrets.yaml.gpg --plan` — observes only and prints what would
   change. Then `uv run --package homelab-bootstrap house-operator run secrets.yaml.gpg`. It:
   - configures the Proxmox host (API token, GPU + USB (Coral) mappings, template; shows exact commands and waits
     for the edits that can lock you out: VLAN-aware bridge, IOMMU/vfio + reboot, ARC);
   - creates and registers the **gh-runner** LXC;
   - restores the tofu state from R2 → `tofu apply` (Talos PKI comes from the state);
   - installs Cilium + Argo CD (versions read from the Applications), gives Argo CD repo access via
     the GitHub App, **restores the Sealed Secrets key from `restic-cluster`**, applies the root app;
   - initialises Vault, **restores the latest `vault-raft` snapshot** (asks first), unseals with the
     snapshot's keys (from the decrypted `vault-init` Secret);
   - restores zigbee2mqtt / mosquitto data from `restic-apps` into the PVCs **before** z2m starts
     (the `wait-for-data` init container blocks until `database.db` exists) — no re-pair.
3. Re-running is always safe: every step observes first, a second run changes nothing. Destructive
   actions need `--allow-destructive <name>` plus an interactive confirmation.
4. **No `vault-raft` snapshot in R2?** The tool initialises a new Vault, applies a live `vault-init`
   Secret, tells you to seal it with `kubeseal` and commit it, and writes `vault.kv_fallback` from the
   input file into KV.

6. (Optional fast path) full etcd restore instead of pure GitOps re-sync:
   `restic -r …/restic-cluster restore latest --tag talos-etcd` →
   `talosctl bootstrap --recover-from=<snap>` on the control-plane.

Once Vault is back, the normal `tofu-apply` workflow works again; re-running the tool is always safe.

> **Cluster-only rebuild** (Vault KV intact, e.g. you re-ran `tofu apply` on a wiped
> cluster): `house-operator run … --phase platform` restores the sealed-secrets key
> automatically from `restic-cluster` before the controller starts — no bundle needed.

---

## Verification
```sh
# roles/policies
vault read auth/github-actions/role/house-operator-backup   # policies: house-operator-ci, vault-snapshot
# backups present
restic -r s3:$R2_S3_API/$R2_BUCKET/restic-cluster snapshots --tag dr   # 3 artifacts
restic -r s3:$R2_S3_API/$R2_BUCKET/restic-apps    snapshots --tag app  # zigbee2mqtt
restic -r …/restic-apps dump latest --tag zigbee2mqtt zigbee2mqtt-backup.zip | bsdtar tf - | grep -E 'database.db|coordinator_backup.json'   # (older snapshots: zigbee2mqtt-data.tar)
# post-recovery
kubectl -n vault get secret vault-init         # decrypts => sealed-secrets key correct
kubectl -n argocd get applications             # Synced/Healthy
```
Logs from both workflows redact IPv4 and never echo secrets; plaintext artifacts
(etcd snapshot, sealed-secrets key) exist only transiently under `umask 077` with a
`trap rm -rf EXIT`, and in the restic repos they are encrypted at rest.
