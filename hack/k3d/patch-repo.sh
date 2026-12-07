#!/usr/bin/env bash
# patch-repo.sh — turn the committed PR content into a CI mirror branch that ArgoCD
# can sync on a GPU-less, Proxmox-less, offline runner.
#
# The mirror is built in a throwaway `git worktree` from the committed HEAD of
# <repo-dir>: the caller's checkout is never switched or modified, and uncommitted
# or untracked files (e.g. a local .env or key) can never end up in the pushed
# branch. The worktree is removed on exit.
#
# Only GIT-CONTENT-level changes live here (things ArgoCD reads from git). Image
# stubbing for unpullable/hardware images is done by Kyverno at admission
# (hack/k3d/policies/), because pattern-based mutation scales to future apps.
#
# Passes (all generic/data-driven unless noted):
#   1. reseal every SealedSecret (found by kind) against the CI controller cert
#   2. rewrite targetRevision -> $CI_REF for every HomeLab.git source on
#      Application CRs (ArgoCD keeps auto-syncing; nothing here causes drift)
#   3. app-specific: Vault dev mode + drop its prod-only PostSync hook; dex single
#      replica; GPU nodeSelector strips; Gateway class cilium -> nginx
#   4. remove Applications annotated `k3d-validate.homelab/expect: skip`
#   5. commit and force-push the result to refs/heads/$CI_REF (ci/k3d/* only)
#
# Usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>
set -euo pipefail

REPO="${1:?usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>}"
CERT="${2:?usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>}"
CI_REF="${3:?usage: patch-repo.sh <repo-dir> <cert-file> <ci-ref>}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Safety: this script force-pushes with a contents:write token. Only ever touch
# the ephemeral ci/k3d/* namespace — never main or any other branch.
case "$CI_REF" in
  ci/k3d/?*) ;;
  *) echo "patch-repo: refusing CI_REF '$CI_REF' (must be under ci/k3d/)" >&2; exit 1 ;;
esac
git check-ref-format "refs/heads/$CI_REF" \
  || { echo "patch-repo: invalid ref name '$CI_REF'" >&2; exit 1; }

WT="$(mktemp -d "${TMPDIR:-/tmp}/k3d-mirror.XXXXXX")"
cleanup() { git -C "$REPO" worktree remove --force "$WT" >/dev/null 2>&1 || rm -rf "$WT"; }
trap cleanup EXIT
git -C "$REPO" worktree add --detach "$WT" HEAD >/dev/null
cd "$WT"
echo "patch-repo: building mirror of $(git rev-parse --short HEAD) for $CI_REF in $WT"

# --- 1. reseal secrets to the CI controller key (fake values) ---
"$HERE/reseal-secrets.sh" "$WT" "$CERT"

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

# --- 3a. Vault: dev mode (auto-unsealed, in-memory) so a fresh Vault is Ready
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
# Documented exemption: the vault-configure-auth PostSync hook configures the
# REAL GitHub/GitHub-Actions/Dex OIDC auth of the prod HA Vault. It cannot run in
# k3d: it waits on the `vault-active` Service (only rendered in HA mode, not dev
# mode) and authenticates with the prod root token from `vault-init` (a mock in
# CI). Left in, it would sit Running forever and fail the operationState gate.
# Its config is still schema-checked by the kubeconform/yaml gates.
vault_hook="k8s/apps/security/vault/configure-auth.yaml"
if [ -f "$vault_hook" ]; then rm -f "$vault_hook"; echo "patch-repo: vault PostSync hook removed (prod-only)"; fi

# --- 3b. dex: single replica. Prod runs 2 with a hostname anti-affinity that
#         can't be satisfied on a single k3d node (2nd replica stays Pending ->
#         app Degraded). Plain values file, yq-safe. ---
dex_vals="k8s/apps/auth/dex/values.yaml"
if [ -f "$dex_vals" ]; then
  yq -i '.replicaCount = 1' "$dex_vals"
  echo "patch-repo: dex -> replicaCount 1"
fi

# --- 3c. GPU: strip the GPU nodeSelector from the degraded GPU DaemonSet/plugin
#         (raw manifest/values, yq-safe). The `nvidia` RuntimeClass is deliberately
#         NOT patched: k3s ships its own `nvidia` RuntimeClass with handler `nvidia`
#         (manifests/runtimes.yaml), identical to the repo's, so it syncs as-is.
#         Rewriting the handler would hit RuntimeClass's immutable `handler` field
#         and leave the app permanently OutOfSync. Frigate is marked expect:degraded
#         (its deployment is a Helm TEMPLATE with {{ }}, which yq cannot edit, and it
#         needs real RTSP cameras to be healthy anyway) so it is not GPU-stripped. ---
gpx="k8s/infra/monitoring/nvidia-gpu-exporter/daemonset.yaml"
[ -f "$gpx" ] && yq -i '
  del(.spec.template.spec.nodeSelector."nvidia.com/gpu.present")
' "$gpx" 2>/dev/null || true

ndp="k8s/infra/gpu/nvidia-device-plugin/values.yaml"
[ -f "$ndp" ] && yq -i '
  del(.nodeSelector."nvidia.com/gpu.present") | del(.runtimeClassName)
' "$ndp" 2>/dev/null || true

# --- 3d. Gateway: swap the Cilium GatewayClass for the nginx-gateway-fabric one ---
while IFS= read -r -d '' g; do
  yq -i '(.spec.gatewayClassName | select(. == "cilium")) = "nginx"' "$g" 2>/dev/null || true
done < <(grep -rl --null 'gatewayClassName: *cilium' k8s 2>/dev/null || true)
echo "patch-repo: gatewayClassName cilium -> nginx"

# --- 4. Remove Applications annotated `k3d-validate.homelab/expect: skip`
#        (e.g. cilium — installing it would break k3d's flannel networking).
#        `degraded` apps are kept (synced) but excluded from the health gate by
#        validate.sh. This annotation lives on the Application in-repo, so adding
#        a new un-simulatable app needs only that one line (scalable). ---
while IFS= read -r -d '' a; do
  exp=$(yq '.metadata.annotations."k3d-validate.homelab/expect" // ""' "$a" 2>/dev/null || echo "")
  kind=$(yq '.kind // ""' "$a" 2>/dev/null || echo "")
  if [ "$kind" = "Application" ] && [ "$exp" = "skip" ]; then
    echo "patch-repo: skip (removed from mirror): $a"
    rm -f "$a"
  fi
done < <(find "$apps_dir/apps" -type f \( -name '*.yaml' -o -name '*.yml' \) -print0 2>/dev/null || true)

# --- 5. commit + force-push the CI mirror branch ---
git add -A
git -c user.name="k3d-ci" -c user.email="k3d-ci@users.noreply.github.com" -c commit.gpgsign=false \
    commit -q -m "ci(k3d): mirror for validation ($CI_REF)"
# --force: the branch name is unique per run, but if a ref with this name was
# left behind (killed run, local re-run) overwrite it rather than fail the gate.
# Scoped to ci/k3d/* by the guard above. No -u: never write upstream config.
git push -q --force origin "HEAD:refs/heads/$CI_REF"
echo "patch-repo: pushed $CI_REF"
