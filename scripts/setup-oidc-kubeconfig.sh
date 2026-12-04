#!/usr/bin/env bash
# Configure an OIDC kubelogin context in ~/.kube/homelab-prod.yaml.
# Run once after Dex and kube-apiserver OIDC are both live.
#
# Prerequisites: kubectl-oidc_login (kubelogin) installed.
# Install: brew install int128/kubelogin/kubelogin
set -euo pipefail

KUBECONFIG="${KUBECONFIG:-$HOME/.kube/homelab-prod.yaml}"
CONTEXT="oidc@prod"
CLUSTER="prod"  # must match the cluster name already in the kubeconfig
# Dex is served over TLS by the in-cluster internal CA; kubelogin must trust it.
CA_FILE="${CA_FILE:-$HOME/.kube/dex-internal-ca.crt}"

# Fetch the internal CA that signs dex.lan (public cert) so kubelogin trusts Dex.
kubectl --kubeconfig="$KUBECONFIG" -n cert-manager get secret internal-ca-key-pair \
  -o jsonpath='{.data.tls\.crt}' | base64 -d > "$CA_FILE"
chmod 600 "$CA_FILE"

# Pull the client secret directly from the cluster (never touches the terminal).
K8S_CLIENT_SECRET=$(kubectl --kubeconfig="$KUBECONFIG" \
  -n dex get secret dex-clients \
  -o jsonpath='{.data.kubernetesClientSecret}' | base64 -d)

# Add the OIDC exec user.
kubectl --kubeconfig="$KUBECONFIG" config set-credentials oidc-user \
  --exec-api-version=client.authentication.k8s.io/v1beta1 \
  --exec-command=kubectl-oidc_login \
  --exec-arg=get-token \
  --exec-arg=--oidc-issuer-url=https://dex.lan/dex \
  --exec-arg=--oidc-client-id=kubernetes \
  "--exec-arg=--oidc-client-secret=${K8S_CLIENT_SECRET}" \
  "--exec-arg=--certificate-authority=${CA_FILE}" \
  --exec-arg=--oidc-extra-scope=groups \
  --exec-arg=--oidc-extra-scope=email

# Add a context that reuses the existing cluster entry.
kubectl --kubeconfig="$KUBECONFIG" config set-context "$CONTEXT" \
  --cluster="$CLUSTER" \
  --user=oidc-user

echo ""
echo "Done. Test with:"
echo "  kubectl --kubeconfig=$KUBECONFIG --context=$CONTEXT get nodes"
echo ""
echo "A browser will open for GitHub login on first use."
echo "Once verified, switch permanently:"
echo "  kubectl config use-context $CONTEXT --kubeconfig=$KUBECONFIG"
