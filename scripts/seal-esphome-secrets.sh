#!/usr/bin/env bash
#
# Seal the ESPHome secrets file into k8s/apps/home/esphome/templates/secrets.sealedsecret.yaml:
#   Secret `esphome-secrets` (namespace haos), key `secrets.yaml` = the whole file, mounted by the Deployment at
#   /config/secrets.yaml (the file the device configs read their `!secret` values from).
#
# Source: k8s/apps/home/esphome/esphome/secrets.yaml (or $ESPHOME_SECRETS_FILE). That plaintext file is
# git-ignored and must NEVER be committed; only the SealedSecret is. The file is piped to kubeseal over
# stdin: nothing is written to disk in plaintext and nothing is passed on argv. This does NOT commit.
#
# Sealing target: the cluster controller via $KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml),
# or offline with KUBESEAL_CERT=/path/to/public-cert.pem.
#
# Env: ESPHOME_NAMESPACE (default haos), ESPHOME_SECRETS_FILE.

set -euo pipefail

KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
NS="${ESPHOME_NAMESPACE:-haos}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="$REPO_ROOT/k8s/apps/home/esphome"
SECRETS_FILE="${ESPHOME_SECRETS_FILE:-$UNIT_DIR/esphome/secrets.yaml}"
OUT="$UNIT_DIR/templates/secrets.sealedsecret.yaml"

for b in kubeseal python3; do
  command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }
done
[ -r "$SECRETS_FILE" ] || { echo "ERROR: secrets file not readable: $SECRETS_FILE" >&2; exit 1; }
if [ -n "${KUBESEAL_CERT:-}" ]; then
  [ -r "$KUBESEAL_CERT" ] || { echo "ERROR: KUBESEAL_CERT not readable: $KUBESEAL_CERT" >&2; exit 1; }
  SEAL_TARGET=(--cert "$KUBESEAL_CERT")
  TARGET_DESC="offline cert $KUBESEAL_CERT"
else
  [ -f "$KUBECONFIG_FILE" ] || { echo "ERROR: kubeconfig not found: $KUBECONFIG_FILE" >&2; exit 1; }
  SEAL_TARGET=(--kubeconfig "$KUBECONFIG_FILE" --controller-namespace kube-system --controller-name sealed-secrets-controller)
  TARGET_DESC="controller via $KUBECONFIG_FILE"
fi

echo "==> ESPHome secrets"
echo "    source    : ${SECRETS_FILE#"$REPO_ROOT"/} (plaintext, git-ignored)"
echo "    namespace : $NS"
echo "    seal with : $TARGET_DESC"
echo "    output    : ${OUT#"$REPO_ROOT"/}"
echo

NS="$NS" python3 -I -c '
import json, os, sys
print(json.dumps({"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": "esphome-secrets", "namespace": os.environ["NS"]},
                  "type": "Opaque",
                  "stringData": {"secrets.yaml": sys.stdin.read()}}))
' < "$SECRETS_FILE" | kubeseal "${SEAL_TARGET[@]}" --scope strict --format yaml > "$OUT.tmp"

mv -f "$OUT.tmp" "$OUT"

echo "==> Done. Review and hand back for commit:"
echo "    git -C \"$REPO_ROOT\" status --short -- k8s/apps/home/esphome/ .gitignore"
echo "secrets.yaml itself is git-ignored; if git lists it as untracked/staged, STOP and fix .gitignore."
