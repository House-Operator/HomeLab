#!/usr/bin/env bash
# Configure kube-apiserver OIDC (authentik) via Talos machine config.
# Talos 1.14 does NOT accept oidc-* as kube-apiserver extraArgs — it requires
# the structured KubeAuthenticationConfig document. authentik is public at
# https://auth.ogizhelev.com (Cloudflare, publicly-valid cert), so the
# apiserver trusts the issuer via system roots — no certificateAuthority needed.
#
# CUTOVER ORDER: run this LAST, after logging in to Argo CD / Grafana / Vault through authentik and after
# checking the issuer string below against `curl .../.well-known/openid-configuration` ("issuer" must be
# identical, trailing slash included). The admin client-certificate kubeconfig does not depend on OIDC and
# keeps working whatever happens here. Do not run while a workflow is applying.
#
# The username claim is `preferred_username` (the GitHub login), NOT `email`: with `claim: email` kube-apiserver also
# demands email_verified=true, which authentik's default email scope never sets for a GitHub sign-in
# ("oidc: email not verified" -> Unauthorized). RBAC is bound to groups, so the username is only an audit label.
#
# Requires: talosctl configured (~/.talos/config), kubectl to the cluster.
set -euo pipefail

CP_NODE_IP="${CP_NODE_IP:-10.10.4.11}"
ISSUER="${ISSUER:-https://auth.ogizhelev.com/application/o/kubernetes/}"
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
          claim: preferred_username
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
