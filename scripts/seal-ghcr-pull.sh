#!/usr/bin/env bash
#
# Switch the own apps (bulsatcom, lpr-management) from a hand-maintained, cluster-wide
# ghcr-pull SealedSecret manifest to the chart-rendered one:
#
#   before  k8s/apps/<..>/<unit>/manifests/ghcr-pull.sealedsecret.yaml   (cluster-wide scope)
#   after   <unit>/values.yaml: sealedImagePullSecrets.ghcr-pull = <strict-scope ciphertext>
#           (the chart renders the SealedSecret in its release namespace; bulsatcom-k8s >= v1.0.4,
#            FrigateLPRManagement.v2 >= v0.2.1)
#
# Why a re-seal is needed: the chart renders STRICT scope (no cluster-wide annotation), so the
# existing cluster-wide ciphertext cannot be reused — the controller would refuse to unseal it.
# Strict ciphertext is bound to <namespace>/<secret name>, hence one value per unit.
#
# Secret handling: the PAT (classic, read:packages) is read from stdin or a silent prompt,
# turned into the .dockerconfigjson IN-PROCESS and piped straight into kubeseal. It is never
# written to disk or put on argv. Only the (public) ciphertext lands in values.yaml.
# The script does NOT commit; review `git diff` and commit yourself.
#
# Run it ONLY after the chart bumps (#129 bulsatcom v1.0.4, #130 lpr-management v0.2.1) are on
# main and your branch is rebased on it — the script refuses to run against an older chart.
#
#   printf '%s' "$GHCR_PAT" | scripts/seal-ghcr-pull.sh        # or run it and type the PAT
#
# Sealing target: the cluster controller via $KUBECONFIG_HOMELAB (default
# ~/.kube/homelab-prod.yaml), or offline with KUBESEAL_CERT=/path/to/public-cert.pem.
# Env: GHCR_USER (default ogizhelev), GHCR_PULL_YES=1 to skip the confirmation.

set -euo pipefail

KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
GHCR_USER="${GHCR_USER:-ogizhelev}"
SECRET_NAME=ghcr-pull

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# unit dir | release namespace | minimum chart version that renders sealedImagePullSecrets
UNITS=(
  "k8s/apps/media/bulsatcom|bulsatcom|1.0.4"
  "k8s/apps/home/lpr-management|lpr-management|0.2.1"
)

for b in kubeseal yq python3 git; do
  command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }
done
if [ -n "${KUBESEAL_CERT:-}" ]; then
  [ -r "$KUBESEAL_CERT" ] || { echo "ERROR: KUBESEAL_CERT not readable: $KUBESEAL_CERT" >&2; exit 1; }
  SEAL_TARGET=(--cert "$KUBESEAL_CERT")
  TARGET_DESC="offline cert $KUBESEAL_CERT"
else
  [ -f "$KUBECONFIG_FILE" ] || { echo "ERROR: kubeconfig not found: $KUBECONFIG_FILE" >&2; exit 1; }
  SEAL_TARGET=(--kubeconfig "$KUBECONFIG_FILE" --controller-namespace kube-system --controller-name sealed-secrets-controller)
  TARGET_DESC="controller via $KUBECONFIG_FILE"
fi

# ── Guard: the unit's own chart must already support the key ───────────────────────────────
# The chart source is the (single) one with a `path:` that is NOT inside this repo's k8s/ tree.
chart_rev() {
  yq '[.spec.sources[] | select(.repoURL != "https://github.com/House-Operator/HomeLab.git" or (.path // "" | test("^k8s/") | not))
       | select(.path != null) | .targetRevision][0]' "$1/application.yaml"
}
version_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n1)" = "$2" ]; }  # $1 >= $2

for entry in "${UNITS[@]}"; do
  IFS='|' read -r dir ns min <<<"$entry"
  [ -f "$dir/application.yaml" ] || { echo "ERROR: $dir/application.yaml missing (wrong branch?)" >&2; exit 1; }
  rev="$(chart_rev "$dir")"; rev="${rev#v}"
  if [ -z "$rev" ] || [ "$rev" = "null" ] || ! version_ge "$rev" "$min"; then
    echo "ERROR: $dir chart is at '${rev:-?}', needs >= $min. Merge the chart bump first, rebase, re-run." >&2
    exit 1
  fi
  [ -f "$dir/manifests/ghcr-pull.sealedsecret.yaml" ] || [ "$(yq '.sealedImagePullSecrets."ghcr-pull" // ""' "$dir/values.yaml")" != "" ] \
    || { echo "ERROR: $dir has neither the old manifest nor the new value — nothing to do?" >&2; exit 1; }
done

echo "==> Re-seal ghcr-pull (strict scope) for:"
for entry in "${UNITS[@]}"; do IFS='|' read -r dir ns _ <<<"$entry"; echo "    $dir  (namespace $ns)"; done
echo "    registry user : $GHCR_USER   seal with: $TARGET_DESC"
echo "    effect        : values.yaml gets sealedImagePullSecrets.$SECRET_NAME; old manifests are git rm'd"
if [ "${GHCR_PULL_YES:-}" != "1" ]; then
  read -rp "Type 'yes' to continue: " ok </dev/tty
  [ "$ok" = "yes" ] || { echo "aborted"; exit 1; }
fi

# ── Read the PAT: piped stdin, else a silent prompt ─────────────────────────────────────────
if [ -t 0 ]; then
  read -rsp "ghcr.io PAT (classic, read:packages) for $GHCR_USER: " PAT </dev/tty; echo
else
  PAT="$(cat)"
fi
[ -n "$PAT" ] || { echo "ERROR: empty PAT" >&2; exit 1; }
export PAT GHCR_USER

# .dockerconfigjson built in-process, handed over on stdin only (python's stdout -> kubeseal).
dockerconfigjson() {
  python3 -I -c '
import base64, json, os
u, p = os.environ["GHCR_USER"], os.environ["PAT"]
print(json.dumps({"auths": {"ghcr.io": {"username": u, "password": p,
      "auth": base64.b64encode(f"{u}:{p}".encode()).decode()}}}), end="")'
}

for entry in "${UNITS[@]}"; do
  IFS='|' read -r dir ns _ <<<"$entry"
  ct="$(dockerconfigjson | kubeseal "${SEAL_TARGET[@]}" --raw --scope strict \
          --namespace "$ns" --name "$SECRET_NAME" --from-file=/dev/stdin)"
  [ -n "$ct" ] || { echo "ERROR: kubeseal returned nothing for $ns" >&2; exit 1; }
  # Plain text edit (yq -i would re-flow blank lines/comments across the whole file): drop an
  # existing top-level sealedImagePullSecrets block (re-run), then append the new one.
  CT="$ct" NAME="$SECRET_NAME" python3 -I - "$dir/values.yaml" <<'PY'
import os, re, sys
path = sys.argv[1]
text = open(path).read()
text = re.sub(r"(?m)^sealedImagePullSecrets:[^\n]*\n(?:[ \t]+[^\n]*\n|[ \t]*\n)*", "", text)
text = text.rstrip("\n") + "\n"
text += f'sealedImagePullSecrets:\n  {os.environ["NAME"]}: "{os.environ["CT"]}"\n'
open(path, "w").write(text)
PY
  if [ -f "$dir/manifests/ghcr-pull.sealedsecret.yaml" ]; then
    git rm -q "$dir/manifests/ghcr-pull.sealedsecret.yaml"
  fi
  echo "    sealed $ns -> $dir/values.yaml (ciphertext ${#ct} chars)"
done
unset PAT

echo
echo "Done (nothing committed). Next:"
echo "  git diff --stat   # expect: 2x values.yaml (+sealedImagePullSecrets), 2x ghcr-pull.sealedsecret.yaml deleted"
echo "  git add -A && git commit -S -m 'feat(apps): render the ghcr-pull SealedSecret from the chart (strict scope)'"
echo "  Then merge: Argo sees the SAME object (ghcr-pull) now owned by the chart source — no prune, no gap."
