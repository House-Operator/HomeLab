#!/usr/bin/env bash
# patch-repo.sh — turn the checked-out PR into a CI mirror branch that ArgoCD
# can sync on a GPU-less, Proxmox-less, offline runner.
#
# Only GIT-CONTENT-level changes live here (things ArgoCD reads from git and that
# are NOT plain k8s objects at admission time). Object-level substitutions (PVC
# size, GPU strip, image stubbing, Gateway class, Vault replicas) are done by
# Kyverno at admission (hack/k3d/policies/*) because pattern-based mutation scales
# to any future app without editing this script.
#
# Passes here (all generic/data-driven unless noted):
#   1. reseal every *.sealedsecret.yaml against the CI controller cert
#   2. rewrite targetRevision -> $CI_REF for every HomeLab.git source
#      (ArgoCD auto-syncs the apps; we do NOT strip syncPolicy.automated —
#       nothing we change causes ArgoCD drift: file patches live in the mirror
#       and Kyverno only mutates Pods, which ArgoCD's controller diff ignores)
#   3. app-specific: Vault dev-mode value; Frigate CPU detector + CPU image
#   4. commit on $CI_REF and push to origin
#
# Usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>
set -euo pipefail

REPO="${1:?usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>}"
CERT="${2:?usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>}"
CI_REF="${3:?usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cd "$REPO"
echo "patch-repo: branch=$CI_REF"
git switch -c "$CI_REF"

# --- 1. reseal secrets to the CI controller key (fake values) ---
"$HERE/reseal-secrets.sh" "$REPO" "$CERT"

# --- 2. point every HomeLab.git source at this CI branch so ArgoCD syncs the
#        patched content (app sources AND the multi-source `$values` refs) ---
apps_dir="k8s/clusters/prod"
while IFS= read -r -d '' f; do
  # Only touch Application CRs — NOT the AppProject or other kinds. (yq -i would
  # otherwise materialize absent paths, e.g. injecting source:null / sources:[]
  # into the AppProject, which the strict CRD schema rejects.)
  [ "$(yq '.kind // ""' "$f" 2>/dev/null || echo "")" = "Application" ] || continue
  # single-source: only if .spec.source exists (else yq would inject source:null)
  if yq -e '.spec | has("source")' "$f" >/dev/null 2>&1; then
    CI_REF="$CI_REF" yq -i \
      '(.spec.source | select(.repoURL | test("HomeLab.git$")) | .targetRevision) = strenv(CI_REF)' "$f"
  fi
  # multi-source: only if .spec.sources exists
  if yq -e '.spec | has("sources")' "$f" >/dev/null 2>&1; then
    CI_REF="$CI_REF" yq -i \
      '(.spec.sources[] | select(.repoURL | test("HomeLab.git$")) | .targetRevision) = strenv(CI_REF)' "$f"
  fi
done < <(find "$apps_dir" -type f \( -name '*.yaml' -o -name '*.yml' \) -print0)

# --- 4a. Vault: dev mode (auto-unsealed, in-memory) so a fresh Vault is Ready
#         without the prod unseal keys. Real values untouched in prod. ---
vault_vals="k8s/apps/security/vault/values.yaml"
if [ -f "$vault_vals" ]; then
  yq -i '
    .server.dev.enabled = true |
    .server.dev.devRootToken = "ci-root" |
    .server.ha.enabled = false |
    .server.standalone.enabled = false
  ' "$vault_vals"
  echo "patch-repo: vault -> dev mode"
fi

# --- 4b. dex: single replica. Prod runs 2 with a hostname anti-affinity that
#         can't be satisfied on a single k3d node (2nd replica stays Pending ->
#         app Degraded). Plain values file, yq-safe. ---
dex_vals="k8s/apps/auth/dex/values.yaml"
if [ -f "$dex_vals" ]; then
  yq -i '.replicaCount = 1' "$dex_vals"
  echo "patch-repo: dex -> replicaCount 1"
fi

# --- 4c. GPU: make the nvidia RuntimeClass resolve to runc, and strip the GPU
#         nodeSelector from the degraded GPU DaemonSet/plugin (raw manifest/values,
#         yq-safe). Frigate is marked expect:degraded (its deployment is a Helm
#         TEMPLATE with {{ }}, which yq cannot edit, and it needs real RTSP cameras
#         to be healthy anyway) so it is not GPU-stripped here. ---
rtc="k8s/infra/gpu/runtimeclass/runtimeclass.yaml"
[ -f "$rtc" ] && { yq -i '(.handler | select(. == "nvidia")) = "runc"' "$rtc"; echo "patch-repo: runtimeclass handler -> runc"; }

# nvidia-gpu-exporter daemonset (raw manifest)
gpx="k8s/infra/monitoring/nvidia-gpu-exporter/daemonset.yaml"
[ -f "$gpx" ] && yq -i '
  del(.spec.template.spec.nodeSelector."nvidia.com/gpu.present")
' "$gpx" 2>/dev/null || true

# nvidia-device-plugin chart values: drop GPU nodeSelector/runtimeClassName
ndp="k8s/infra/gpu/nvidia-device-plugin/values.yaml"
[ -f "$ndp" ] && yq -i '
  del(.nodeSelector."nvidia.com/gpu.present") | del(.runtimeClassName)
' "$ndp" 2>/dev/null || true

# --- 4d. Gateway: swap the Cilium GatewayClass for the nginx-gateway-fabric one ---
while IFS= read -r -d '' g; do
  yq -i '(.spec.gatewayClassName | select(. == "cilium")) = "nginx"' "$g" 2>/dev/null || true
done < <(grep -rlZ 'gatewayClassName: *cilium' k8s 2>/dev/null || true)
echo "patch-repo: gatewayClassName cilium -> nginx"

# --- 4e. Remove Applications annotated `k3d-validate.homelab/expect: skip`
#         (e.g. cilium — installing it would break k3d's flannel networking).
#         `degraded` apps are kept (synced) but excluded from the health gate by
#         validate.sh. This annotation lives on the Application in-repo, so adding
#         a new un-simulatable app needs only that one line (scalable). ---
while IFS= read -r -d '' a; do
  exp=$(yq '.metadata.annotations."k3d-validate.homelab/expect" // ""' "$a" 2>/dev/null || echo "")
  kind=$(yq '.kind // ""' "$a" 2>/dev/null || echo "")
  if [ "$kind" = "Application" ] && [ "$exp" = "skip" ]; then
    echo "patch-repo: skip (removed from mirror): ${a#"$REPO"/}"
    rm -f "$a"
  fi
done < <(find "$apps_dir/apps" -type f \( -name '*.yaml' -o -name '*.yml' \) -print0 2>/dev/null || true)

# --- 5. commit + push the CI mirror branch ---
git add -A
git -c user.name="k3d-ci" -c user.email="k3d-ci@users.noreply.github.com" \
    commit -q -m "ci(k3d): mirror for validation ($CI_REF)"
git push -q -u origin "$CI_REF"
echo "patch-repo: pushed $CI_REF"
