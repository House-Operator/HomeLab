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
#   3. drop syncPolicy.automated from every Application (sync is driven explicitly;
#      avoids self-heal fighting Kyverno's admission mutations)
#   4. app-specific: Vault dev-mode value; Frigate CPU detector + CPU image
#   5. commit on $CI_REF and push to origin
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
  # --- 3. drop automated sync so self-heal doesn't revert Kyverno mutations ---
  yq -i 'del(.spec.syncPolicy.automated)' "$f"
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

# --- 4b. Frigate: CPU detector + CPU image (no TensorRT/GPU on the runner) ---
fcfg="k8s/apps/media/frigate/templates/configmap-config.yaml"
if [ -f "$fcfg" ]; then
  # The config lives as a block-scalar string under data["config.yaml"]; load,
  # swap the onnx/TensorRT detector for the built-in CPU detector, write back.
  tmp=$(mktemp)
  yq '.data["config.yaml"]' "$fcfg" > "$tmp"
  yq -i '.detectors = {"cpu": {"type": "cpu"}} | del(.model)' "$tmp" 2>/dev/null || true
  cfg="$(cat "$tmp")" yq -i '.data["config.yaml"] = strenv(cfg)' "$fcfg"
  rm -f "$tmp"
  echo "patch-repo: frigate -> CPU detector"
fi
fdep="k8s/apps/media/frigate/values.yaml"
if [ -f "$fdep" ]; then
  yq -i '(.image.tag | select(. == "*tensorrt*")) |= sub("-tensorrt.*", "")' "$fdep" 2>/dev/null || true
fi

# --- 4c. GPU scheduling: the runner has no GPU, no `nvidia` containerd handler,
#         and no `nvidia.com/gpu.present` node label (labeling it would break the
#         many inverse `DoesNotExist` affinities). So: make the nvidia RuntimeClass
#         resolve to runc, and strip the GPU nodeSelector/resources from the known
#         GPU workloads. (Kyverno also carries a generic gpu-strip for future apps.)
rtc="k8s/infra/gpu/runtimeclass/runtimeclass.yaml"
[ -f "$rtc" ] && { yq -i '(.handler | select(. == "nvidia")) = "runc"' "$rtc"; echo "patch-repo: runtimeclass handler -> runc"; }

# frigate deployment template: drop GPU nodeSelector + gpu resources + runtimeClassName
ftpl="k8s/apps/media/frigate/templates/deployment.yaml"
[ -f "$ftpl" ] && yq -i '
  del(.spec.template.spec.nodeSelector."nvidia.com/gpu.present") |
  del(.spec.template.spec.runtimeClassName) |
  (.spec.template.spec.containers[]?.resources.requests."nvidia.com/gpu") |= del(.) |
  (.spec.template.spec.containers[]?.resources.limits."nvidia.com/gpu")   |= del(.)
' "$ftpl" 2>/dev/null || true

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
