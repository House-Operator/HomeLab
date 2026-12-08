#!/usr/bin/env bash
#
# BREAK-GLASS COLD START — rebuild the cluster from scratch when Vault does NOT
# exist yet (full DR). It mirrors .github/workflows/bootstrap.yaml but sources every
# secret from the DECRYPTED offline bundle (scripts/dr-bundle.sh output) instead of
# in-cluster Vault, breaking the "CI needs Vault / Vault is in the cluster" circularity.
# It also applies the Sealed Secrets key from the bundle before Argo CD takes over.
#
# Run on the self-hosted runner (reaches Proxmox VLAN6 + Talos/k8s VLAN4), AFTER you
# have decrypted the bundle to a local dir. Once Vault is back up, revert to the
# normal Vault-backed bootstrap/tofu-apply workflows. See docs/disaster-recovery.md.
#
# Usage:  TF_STATE_DIR=/path/to/tfstate ./scripts/dr-cold-start.sh /path/to/decrypted-bundle

set -euo pipefail
redact() { sed -u -E 's#([0-9]{1,3}\.){3}[0-9]{1,3}#x.x.x.x#g'; }

BUNDLE="${1:?usage: dr-cold-start.sh <decrypted-bundle-dir>}"
[ -f "$BUNDLE/sealed-secrets-key.yaml" ] || { echo "ERROR: $BUNDLE is not a DR bundle (no sealed-secrets-key.yaml)" >&2; exit 1; }
for b in kubectl helm tofu jq rclone; do command -v "$b" >/dev/null || { echo "ERROR: '$b' not in PATH" >&2; exit 1; }; done
cd "$(git rev-parse --show-toplevel)"
umask 077

TF_STATE_DIR="${TF_STATE_DIR:-$HOME/dr-tfstate}"; mkdir -p "$TF_STATE_DIR"
j() { jq -r "$2" "$BUNDLE/$1"; }

# ── Secrets from the bundle ───────────────────────────────────────────────
TF_VAR_tf_state_passphrase="$(j vault-tofu.json .state_passphrase)"; export TF_VAR_tf_state_passphrase
TF_VAR_proxmox_api_token="$(j vault-proxmox-hp.json .provider_api_token)"; export TF_VAR_proxmox_api_token
PROXMOX_HOST="$(j vault-proxmox-hp.json .host)"
R2_S3_API="$(j vault-r2.json .s3_api)"; R2_BUCKET="$(j vault-r2.json .bucket)"
export RCLONE_CONFIG_R2_TYPE=s3 RCLONE_CONFIG_R2_PROVIDER=Cloudflare RCLONE_CONFIG_R2_REGION=auto
RCLONE_CONFIG_R2_ACCESS_KEY_ID="$(j vault-r2.json .access_key_id)"; export RCLONE_CONFIG_R2_ACCESS_KEY_ID
RCLONE_CONFIG_R2_SECRET_ACCESS_KEY="$(j vault-r2.json .secret_access_key)"; export RCLONE_CONFIG_R2_SECRET_ACCESS_KEY
export RCLONE_CONFIG_R2_ENDPOINT="$R2_S3_API"

# ── SSH to PVE (bpg provider needs it for image import) ───────────────────
eval "$(ssh-agent -s)" >/dev/null
j vault-proxmox-hp.json .ssh_private_key | ssh-add - >/dev/null 2>&1
ssh-keyscan -H "$PROXMOX_HOST" >> ~/.ssh/known_hosts 2>/dev/null || true

# ── 1. Restore state from R2 + provision (tofu) ───────────────────────────
echo "== Restoring tofu state from R2 =="
[ -f "$TF_STATE_DIR/prod.tfstate" ] || rclone copyto --s3-no-check-bucket "r2:${R2_BUCKET}/prod.tfstate" "$TF_STATE_DIR/prod.tfstate"
( cd tofu/clusters/prod
  tofu init -input=false -backend-config="path=${TF_STATE_DIR}/prod.tfstate" 2>&1 | redact
  echo "== tofu apply (re-provision Talos VMs; machine PKI comes from restored state) =="
  tofu apply -input=false -no-color -auto-approve 2>&1 | redact
  tofu output -raw kubeconfig > "$HOME/.dr-kubeconfig" )
export KUBECONFIG="$HOME/.dr-kubeconfig"

# ── 2. CNI + Argo CD (same versions/values as bootstrap.yaml) ─────────────
{
  kubectl get nodes || true
  kubectl apply --server-side -f k8s/infra/network/gateway-api-crds/manifests/standard-install-v1.6.3.yaml
  helm repo add cilium https://helm.cilium.io; helm repo update
  helm upgrade --install cilium cilium/cilium --version 1.20.5 --namespace kube-system \
    -f k8s/infra/network/cilium/values.yaml \
    --set prometheus.serviceMonitor.enabled=false \
    --set operator.prometheus.serviceMonitor.enabled=false \
    --set hubble.metrics.serviceMonitor.enabled=false
  kubectl wait --for=condition=Ready nodes --all --timeout=5m
  kubectl -n kube-system rollout restart deploy/cilium-operator
  kubectl -n kube-system rollout status deploy/cilium-operator --timeout=3m
  helm repo add argo https://argoproj.github.io/argo-helm; helm repo update
  helm upgrade --install argocd argo/argo-cd --version 10.20.4 --namespace argocd --create-namespace \
    -f k8s/infra/controllers/argocd/values.yaml --wait --timeout 6m
} 2>&1 | redact

# ── 3. Argo CD repo access via GitHub App (from the bundle) ───────────────
GHAPP_PEM="$(mktemp)"; trap 'rm -f "$GHAPP_PEM"' EXIT
j vault-github-app.json .private_key > "$GHAPP_PEM"
kubectl create secret generic repo-homelab -n argocd \
  --from-literal=type=git \
  --from-literal=url=https://github.com/House-Operator/HomeLab.git \
  --from-literal=githubAppID="$(j vault-github-app.json .app_id)" \
  --from-literal=githubAppInstallationID="$(j vault-github-app.json .installation_id)" \
  --from-file=githubAppPrivateKey="$GHAPP_PEM" \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl label secret repo-homelab -n argocd argocd.argoproj.io/secret-type=repository --overwrite

# ── 4. Restore the Sealed Secrets key BEFORE Argo syncs the controller ────
echo "== Restoring Sealed Secrets key from the bundle (so vault-init + all SealedSecrets decrypt) =="
kubectl apply -f "$BUNDLE/sealed-secrets-key.yaml"

# ── 5. Hand control to Argo CD ────────────────────────────────────────────
kubectl apply -f k8s/clusters/prod/project.yaml
kubectl apply -f k8s/clusters/prod/root.yaml
echo
echo "Cold start complete. Argo CD is syncing. Next (see docs/disaster-recovery.md):"
echo "  - Vault comes up and is unsealed with the bundle's keys (unseal.yaml)."
echo "  - If Vault KV was lost, restore the raft snapshot from restic-cluster."
echo "  - Seed zigbee2mqtt/mosquitto data from restic-apps before z2m starts (no re-pair)."
