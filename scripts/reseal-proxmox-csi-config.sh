#!/usr/bin/env bash
# Reseal proxmox-csi-config with the VLAN 4 Proxmox API URL.
#
# Run AFTER adding 10.10.4.2 to the Proxmox host (vmbr0.4):
#   ssh hp pvesh create /nodes/hp/network \
#     --type vlan --name vmbr0.4 --address 10.10.4.2 --netmask 255.255.255.0
#   ssh hp pvesh post /nodes/hp/network --revert 0
#
# Then run this script from the repo root:
#   bash scripts/reseal-proxmox-csi-config.sh
set -euo pipefail

KUBECONFIG="${KUBECONFIG:-$HOME/.kube/homelab-prod.yaml}"
SEALED_PATH="k8s/infra/storage/proxmox-csi/extra/proxmox-csi-config.sealedsecret.yaml"

echo "==> Fetching current proxmox-csi-config and updating URL to 10.10.4.2..."
CONFIG=$(kubectl --kubeconfig="$KUBECONFIG" get secret proxmox-csi-config \
  -n csi-proxmox -o jsonpath='{.data.config\.yaml}' | base64 -d)

# Replace 10.10.6.5 with 10.10.4.2 in the config
UPDATED=$(echo "$CONFIG" | sed 's|10\.10\.6\.5|10.10.4.2|g')

echo "==> Sealing updated config..."
echo "$UPDATED" | \
  kubectl --kubeconfig="$KUBECONFIG" create secret generic proxmox-csi-config \
    --namespace csi-proxmox \
    --from-file=config.yaml=/dev/stdin \
    --dry-run=client -o yaml | \
  kubeseal \
    --kubeconfig="$KUBECONFIG" \
    --controller-namespace kube-system \
    --controller-name sealed-secrets-controller \
    --format yaml \
    --namespace csi-proxmox \
  > "${SEALED_PATH}.tmp"

# Verify it looks right
if grep -q 'encryptedData' "${SEALED_PATH}.tmp"; then
  mv "${SEALED_PATH}.tmp" "$SEALED_PATH"
  echo "==> Written to $SEALED_PATH"
  echo ""
  echo "==> Now restart the CSI controller to pick up the new secret:"
  echo "    kubectl --kubeconfig=$KUBECONFIG delete secret proxmox-csi-config -n csi-proxmox"
  echo "    kubectl --kubeconfig=$KUBECONFIG rollout restart deployment sealed-secrets-controller -n kube-system"
  echo ""
  echo "==> Then commit and push:"
  echo "    git add $SEALED_PATH && git commit -m 'fix(storage): update proxmox-csi-config to VLAN4 API URL'"
  echo "    git push"
else
  rm -f "${SEALED_PATH}.tmp"
  echo "ERROR: sealing failed" >&2
  exit 1
fi
