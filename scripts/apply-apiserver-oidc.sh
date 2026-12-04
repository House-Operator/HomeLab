#!/usr/bin/env bash
# Configure kube-apiserver OIDC (Dex) via Talos machine config.
# Talos 1.14 does NOT accept oidc-* as kube-apiserver extraArgs — it requires
# the structured KubeAuthenticationConfig document. The Dex issuer is served
# over TLS by the in-cluster internal-ca, which only exists after bootstrap,
# so this runs POST-bootstrap (not from the tofu machine-config template).
#
# Requires: talosctl configured (~/.talos/config), kubectl to the cluster.
set -euo pipefail

CP_NODE_IP="${CP_NODE_IP:-10.10.4.11}"
ISSUER="${ISSUER:-https://dex.lan/dex}"
CLIENT_ID="${CLIENT_ID:-kubernetes}"
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

# Internal CA that signs dex.lan's serving cert — apiserver must trust it.
kubectl -n cert-manager get secret internal-ca-key-pair \
  -o jsonpath='{.data.tls\.crt}' | base64 -d > "$WORKDIR/ca.crt"

CA_INDENTED=$(sed 's/^/          /' "$WORKDIR/ca.crt")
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
        certificateAuthority: |
${CA_INDENTED}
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
