#!/usr/bin/env bash
# bootstrap.sh — stand up the k3d prod-replica and hand off to validate.sh.
#
# Steps:
#   1. create the k3d cluster (hack/k3d/k3d.yaml)
#   2. install the out-of-band pieces ArgoCD expects to pre-exist on this runner:
#        - `nvme` StorageClass aliased to local-path (so nvme PVCs bind)
#        - nginx-gateway-fabric (GatewayClass "nginx") — Cilium's gateway substitute
#        - sealed-secrets controller (SAME chart/version/name as the repo app, so
#          the `sealed-secrets` Application adopts it cleanly) -> fetch its cert
#        - Kyverno + the slim mutation policies (hack/k3d/policies)
#        - ArgoCD (the `argocd` Application later self-manages it)
#   3. patch-repo.sh -> push the CI mirror branch
#   4. apply the AppProject + a root Application pointing at the mirror branch
#   5. kick an initial sync; validate.sh does the waiting/asserting
#
# Env:
#   CI_REF         git branch name for the mirror (CI sets it per run; locally
#                  defaults to ci/k3d/local-<epoch>). Must be under ci/k3d/.
#   GIT_REMOTE_URL origin URL for the mirror push (default: current `origin`)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
if [ -z "${CI_REF:-}" ]; then
  if [ -n "${GITHUB_SHA:-}" ]; then CI_REF="ci/k3d/${GITHUB_SHA:0:12}"; else CI_REF="ci/k3d/local-$(date +%s)"; fi
fi

SEALED_SECRETS_VERSION=""   # derived from the repo below
ARGOCD_NS="argocd"

log() { printf '\n=== %s ===\n' "$*"; }

# Derive chart versions from the repo's ArgoCD Application specs so a version bump
# in k8s/ is actually exercised here (and fails loudly if it can't install/pull)
# instead of this script silently drifting from prod. Only the components the repo
# itself pins are derived; CI-only substitutes (nginx-gateway-fabric, Kyverno, and
# k3d/k3s) have no repo equivalent and stay pinned in CI config.
chart_ver() {  # <app-file> <chart-name> -> its targetRevision
  yq "([.spec.source] + (.spec.sources // []))[] | select(.chart == \"$2\") | .targetRevision" "$1" 2>/dev/null | head -1
}
SEALED_SECRETS_VERSION="$(chart_ver "$REPO/k8s/infra/controllers/sealed-secrets/application.yaml" sealed-secrets)"
ARGOCD_CHART_VERSION="$(chart_ver "$REPO/k8s/infra/controllers/argocd/application.yaml" argo-cd)"
: "${SEALED_SECRETS_VERSION:?could not read sealed-secrets chart version from k8s/infra/controllers/sealed-secrets/application.yaml}"
: "${ARGOCD_CHART_VERSION:?could not read argo-cd chart version from k8s/infra/controllers/argocd/application.yaml}"
echo "chart versions from repo: sealed-secrets=$SEALED_SECRETS_VERSION argo-cd=$ARGOCD_CHART_VERSION"

log "create k3d cluster"
k3d cluster delete homelab-ci >/dev/null 2>&1 || true
k3d cluster create --config "$HERE/k3d.yaml"
kubectl wait --for=condition=Ready node --all --timeout=120s

log "nvme StorageClass -> local-path (default)"
kubectl apply -f - <<'YAML'
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: nvme
  annotations:
    storageclass.kubernetes.io/is-default-class: "true"
provisioner: rancher.io/local-path
volumeBindingMode: WaitForFirstConsumer
reclaimPolicy: Delete
YAML
# k3d's bundled local-path SC must not also claim default.
kubectl annotate storageclass local-path storageclass.kubernetes.io/is-default-class- >/dev/null 2>&1 || true

log "Gateway API CRDs (repo-vendored) + nginx-gateway-fabric (Gateway controller)"
# Use the SAME Gateway API CRDs the repo ships (apply the whole dir so a version
# bump of the vendored bundle is picked up automatically, no filename to update).
kubectl apply --server-side -f "$REPO/k8s/infra/network/gateway-api-crds/manifests/"
# NGF replaces Cilium's gateway controller; chart default GatewayClass is "nginx"
# (patch-repo rewrites gatewayClassName cilium -> nginx to match).
helm upgrade --install ngf oci://ghcr.io/nginx/charts/nginx-gateway-fabric \
  --version 1.6.1 -n nginx-gateway --create-namespace --wait --timeout 5m
kubectl -n nginx-gateway rollout status deploy -l app.kubernetes.io/instance=ngf --timeout=180s || true

log "sealed-secrets controller (adopt-compatible with the repo app)"
helm repo add sealed-secrets https://bitnami.github.io/sealed-secrets
helm repo update sealed-secrets
helm upgrade --install sealed-secrets sealed-secrets/sealed-secrets \
  --version "$SEALED_SECRETS_VERSION" -n kube-system \
  -f "$REPO/k8s/infra/controllers/sealed-secrets/values.yaml" --wait
CERT="$(mktemp)"
kubeseal --controller-name sealed-secrets-controller --controller-namespace kube-system \
  --fetch-cert > "$CERT"
echo "fetched sealed-secrets cert -> $CERT"

log "Kyverno + CI mutation policies"
helm repo add kyverno https://kyverno.github.io/kyverno
helm repo update kyverno
# Current Kyverno (1.20+); policies use the CEL MutatingPolicy API
# (policies.kyverno.io/v1), which replaced the removed kyverno.io/v1 ClusterPolicy.
helm upgrade --install kyverno kyverno/kyverno \
  -n kyverno --create-namespace --wait
# Wait for the MutatingPolicy CRD to register before applying policies.
kubectl wait --for=condition=Established crd/mutatingpolicies.policies.kyverno.io --timeout=120s || true
kubectl apply -f "$HERE/policies/"

log "ArgoCD (bootstrap; later self-managed by the argocd app)"
kubectl create namespace "$ARGOCD_NS" --dry-run=client -o yaml | kubectl apply -f -
helm repo add argo https://argoproj.github.io/argo-helm
helm repo update argo
# Minimal install; the repo's argocd Application reconciles full config afterward.
# Chart version comes from the repo's argocd app (derived above) so the AppProject/
# Application CRDs match and a repo bump is exercised here.
helm upgrade --install argocd argo/argo-cd -n "$ARGOCD_NS" --version "$ARGOCD_CHART_VERSION" \
  --set configs.params."server\.insecure"=true --wait
kubectl -n "$ARGOCD_NS" rollout status deploy/argocd-repo-server --timeout=180s

log "patch-repo -> push CI mirror branch ($CI_REF)"
"$HERE/patch-repo.sh" "$REPO" "$CERT" "$CI_REF"

log "apply AppProject + root (pointing at the mirror)"
kubectl apply -f "$REPO/k8s/clusters/prod/project.yaml"
# Keep root's canonical repoURL (public HomeLab.git, cloneable without creds) and
# its automated sync; only retarget it to the mirror branch. ArgoCD then auto-syncs
# root -> creates the child Applications (also pinned to the mirror) -> they
# auto-sync. validate.sh only waits + gates on health (no manual sync driving).
CI_REF="$CI_REF" yq '.spec.source.targetRevision = strenv(CI_REF)' \
  "$REPO/k8s/clusters/prod/root.yaml" | kubectl apply -f -

log "initial sync kick"
# Let ArgoCD discover children, then sync in wave order via the CLI in validate.sh.
kubectl -n "$ARGOCD_NS" wait --for=condition=available deploy/argocd-applicationset-controller --timeout=120s || true
echo "CERT=$CERT" > "$HERE/.bootstrap-env"
echo "CI_REF=$CI_REF" >> "$HERE/.bootstrap-env"
echo "bootstrap complete — run validate.sh"
