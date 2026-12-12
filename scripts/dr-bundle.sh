#!/usr/bin/env bash
#
# Produce the OFFLINE DISASTER-RECOVERY BUNDLE — the break-glass root of trust for
# rebuilding the cluster from scratch (see docs/disaster-recovery.md).
#
# It collects the irreducible secrets that CANNOT be recovered from git/R2 alone
# during a full rebuild (because Vault is down and the sealed-secrets key is gone):
#   - the Sealed Secrets controller private key (unlocks every committed SealedSecret)
#   - Vault unseal keys + root token (vault-init)
#   - Vault KV: tofu passphrase, R2 creds, restic password, Proxmox token+SSH, GitHub App
#
# It writes them to a throwaway dir OUTSIDE any cloud-sync tree, then PRINTS the
# command to encrypt the bundle to offline media. It never commits, never uploads,
# and refuses to run under OneDrive/CloudStorage.
#
# Prereqs: kubectl (KUBECONFIG), yq, jq, and a `vault` CLI already authenticated to
# https://vault.lan (VAULT_ADDR + a valid token / `vault login`).
#
# Usage:  VAULT_ADDR=https://vault.lan ./scripts/dr-bundle.sh
# Refresh: after any secret/key rotation, and on a quarterly review.

set -euo pipefail

case "$PWD" in
  *OneDrive*|*CloudStorage*)
    echo "ERROR: refusing to stage a plaintext DR bundle under a cloud-sync path ($PWD)." >&2
    echo "       cd to a local, non-synced directory (e.g. ~/dr) and re-run." >&2
    exit 1 ;;
esac

for b in kubectl yq jq vault; do
  command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }
done

export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/homelab-prod.yaml}"
export VAULT_ADDR="${VAULT_ADDR:-https://vault.lan}"
# The internal CA (public cert, committed) - the vault CLI does not trust it by itself.
export VAULT_CACERT="${VAULT_CACERT:-$(cd "$(dirname "$0")/.." && pwd)/ci/internal-ca.crt}"

OUT="$(mktemp -d "${TMPDIR:-/tmp}/dr-bundle.XXXXXX")"
umask 077
echo "Staging bundle in: $OUT"

# 1. Sealed Secrets controller private key (sanitized — applies cleanly on a fresh cluster).
kubectl get secret -n kube-system -l sealedsecrets.bitnami.com/sealed-secrets-key -o yaml \
  | yq 'del(.items[].metadata.resourceVersion, .items[].metadata.uid,
            .items[].metadata.creationTimestamp, .items[].metadata.managedFields,
            .items[].metadata.ownerReferences, .items[].metadata.generation)' \
  > "$OUT/sealed-secrets-key.yaml"

# 2. Vault unseal keys + root token (decrypted from the live vault-init Secret).
kubectl get secret vault-init -n vault -o json \
  | jq -r '.data | map_values(@base64d)' > "$OUT/vault-init.json"

# 3. Vault KV secrets needed to bootstrap before an in-cluster Vault exists.
for p in proxmox/hp tofu github-app r2 restic; do
  vault kv get -format=json "house-operator/$p" | jq '.data.data' \
    > "$OUT/vault-$(echo "$p" | tr '/' '-').json"
done

echo
echo "Bundle staged. Contents:"
# shellcheck disable=SC2012 # controlled bundle dir, filenames are known-safe; find -printf isn't portable to macOS
ls -1 "$OUT" | sed 's/^/  /'
echo
echo "Encrypt to OFFLINE media (passphrase prompt), then shred the plaintext:"
echo "  tar czf - -C '$OUT' . | age -p > dr-bundle-\$(date +%F).age"
echo "  find '$OUT' -type f -exec shred -u {} + && rmdir '$OUT'"
echo
echo "Store the .age file on offline media / a password manager — NEVER under OneDrive, NEVER in git."
