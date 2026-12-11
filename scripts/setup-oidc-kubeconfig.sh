#!/usr/bin/env bash
# Configure an OIDC kubelogin context in ~/.kube/homelab-prod.yaml.
# Run once after authentik and kube-apiserver OIDC (scripts/apply-apiserver-oidc.sh) are both live.
#
# Prerequisites: kubectl-oidc_login (kubelogin) installed.
# Install: brew install int128/kubelogin/kubelogin
#
# The `kubernetes` client in authentik is a PUBLIC client (authorization code + PKCE): there is no client
# secret, so nothing sensitive lands in the kubeconfig and anyone in an allowed team can set this up
# without cluster access.
set -euo pipefail

KUBECONFIG="${KUBECONFIG:-$HOME/.kube/homelab-prod.yaml}"
CONTEXT="oidc@prod"
CLUSTER="prod"  # must match the cluster name already in the kubeconfig
# authentik is public at https://auth.ogizhelev.com (Cloudflare, publicly-valid cert) — kubelogin trusts it
# via system roots. The issuer is the per-application one, trailing slash included.
ISSUER="${ISSUER:-https://auth.ogizhelev.com/application/o/kubernetes/}"

# Add the OIDC exec user. `profile` carries the groups claim; offline_access gives a refresh token so you do
# not open the browser every hour (refresh tokens live 12h, see the authentik blueprint).
kubectl --kubeconfig="$KUBECONFIG" config set-credentials oidc-user \
  --exec-api-version=client.authentication.k8s.io/v1beta1 \
  --exec-command=kubectl-oidc_login \
  --exec-arg=get-token \
  "--exec-arg=--oidc-issuer-url=${ISSUER}" \
  --exec-arg=--oidc-client-id=kubernetes \
  --exec-arg=--oidc-use-pkce \
  --exec-arg=--oidc-extra-scope=profile \
  --exec-arg=--oidc-extra-scope=email \
  --exec-arg=--oidc-extra-scope=offline_access

# Add a context that reuses the existing cluster entry.
kubectl --kubeconfig="$KUBECONFIG" config set-context "$CONTEXT" \
  --cluster="$CLUSTER" \
  --user=oidc-user

echo ""
echo "Done. Test with:"
echo "  kubectl --kubeconfig=$KUBECONFIG --context=$CONTEXT get nodes"
echo ""
echo "A browser will open for GitHub / passkey login on first use."
echo "Once verified, switch permanently:"
echo "  kubectl config use-context $CONTEXT --kubeconfig=$KUBECONFIG"
