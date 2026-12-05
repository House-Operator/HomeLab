#!/usr/bin/env bash
# Configure kube-apiserver OIDC (Dex) via Talos machine config.
# Talos 1.14 does NOT accept oidc-* as kube-apiserver extraArgs — it requires
# the structured KubeAuthenticationConfig document. Dex is public at
# https://dex.ogizhelev.com/dex (Cloudflare, publicly-valid cert), so the
# apiserver trusts the issuer via system roots — no certificateAuthority needed.
#
# Requires: talosctl configured (~/.talos/config), kubectl to the cluster.
set -euo pipefail

CP_NODE_IP="${CP_NODE_IP:-10.10.4.11}"
ISSUER="${ISSUER:-https://dex.ogizhelev.com/dex}"
CLIENT_ID="${CLIENT_ID:-kubernetes}"
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

cat > "$WORKDIR/patch.yaml" <<EOF
apiVersion: v1alpha1
kind: KubeAuthenticationConfig
configuration:
  anonymous:
    enabled: true
    conditions:
      - path: /livez
      - path: /readyz
      - path: /healthz
  jwt:
    - issuer:
        url: ${ISSUER}
        audiences:
          - ${CLIENT_ID}
      claimMappings:
        username:
          claim: email
          prefix: ""
        groups:
          claim: groups
          prefix: ""
EOF

echo "Dry-run:"
talosctl -n "$CP_NODE_IP" patch machineconfig -p "@$WORKDIR/patch.yaml" --dry-run | tail -5
echo "Applying (persistent, no reboot)..."
talosctl -n "$CP_NODE_IP" patch machineconfig -p "@$WORKDIR/patch.yaml" --mode no-reboot
echo "Done. Watch: kubectl get --raw /healthz"
