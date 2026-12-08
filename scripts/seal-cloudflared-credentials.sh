#!/usr/bin/env bash
# Seal cloudflared tunnel credentials and commit.
#
# Prerequisites:
#   1. Download credentials.json from Cloudflare Zero Trust:
#      Zero Trust → Networks → Tunnels → your tunnel → Configure → Credentials → Download
#   2. Place the file at /tmp/cloudflared-credentials.json (or set CREDS_FILE env var)
#   3. Run this script from the repo root:
#      bash scripts/seal-cloudflared-credentials.sh
set -euo pipefail

KUBECONFIG="${KUBECONFIG:-$HOME/.kube/homelab-prod.yaml}"
CREDS_FILE="${CREDS_FILE:-/tmp/cloudflared-credentials.json}"
SEALED_PATH="k8s/infra/network/cloudflared/manifests/cloudflared-credentials.sealedsecret.yaml"

if [[ ! -f "$CREDS_FILE" ]]; then
  echo "ERROR: credentials file not found at $CREDS_FILE" >&2
  echo "Download from: Zero Trust → Networks → Tunnels → <tunnel> → Configure → Credentials → Download" >&2
  exit 1
fi

echo "==> Sealing cloudflared-credentials..."
kubectl --kubeconfig="$KUBECONFIG" create secret generic cloudflared-credentials \
  --namespace cloudflared \
  --from-file=credentials.json="$CREDS_FILE" \
  --dry-run=client -o yaml | \
  kubeseal \
    --kubeconfig="$KUBECONFIG" \
    --controller-namespace kube-system \
    --controller-name sealed-secrets-controller \
    --format yaml \
    --namespace cloudflared \
  > "${SEALED_PATH}.tmp"

if grep -q 'encryptedData' "${SEALED_PATH}.tmp"; then
  mv "${SEALED_PATH}.tmp" "$SEALED_PATH"
  echo "==> Written to $SEALED_PATH"
  # Shred the plaintext credentials
  rm -Pf "$CREDS_FILE" 2>/dev/null || rm -f "$CREDS_FILE"
  echo "==> Credentials file shredded."
  echo ""
  echo "==> Commit and push:"
  echo "    git add $SEALED_PATH && git commit -m 'feat(network): seal cloudflared tunnel credentials'"
  echo "    git push"
else
  rm -f "${SEALED_PATH}.tmp"
  echo "ERROR: sealing failed" >&2
  exit 1
fi
