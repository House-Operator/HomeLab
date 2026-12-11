#!/usr/bin/env bash
#
# Seal the secrets of the Home Assistant unit (namespace `haos`) into
# k8s/apps/home/home-assistant/templates/:
#   db-app.sealedsecret.yaml         home-assistant-db-app      basic-auth (username + generated password) of
#                                    the application role of the new CloudNativePG database; also the
#                                    source of HA's recorder URL (nothing is generated at runtime)
#   db-import.sealedsecret.yaml      (only with HAOS_IMPORT=1) home-assistant-db-import: username + password of the role that
#                                    CloudNativePG uses ONCE to import the recorder database from
#                                    the old Postgres LXC (asked for interactively, hidden)
#   code-server.sealedsecret.yaml    home-assistant-code-server PASSWORD for code-server (generated)
#
# The DB password is read from the terminal (no echo) and the code-server password is generated
# in-process; both go to kubeseal over stdin/pipes — NOTHING is written to disk or passed on argv
# in plaintext. Only the two SealedSecret files are written; this does NOT commit.
#
# Sealing target: the cluster controller via $KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml),
# or offline with KUBESEAL_CERT=/path/to/public-cert.pem.
#
# Env: HAOS_NAMESPACE (default haos), HAOS_DB_USER (default haos: role of the new database),
#      HAOS_IMPORT=1 to ALSO seal the credentials of the old Postgres LXC (only needed when
#      database.import.enabled is true; by default the recorder database starts fresh).

set -euo pipefail

KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
NS="${HAOS_NAMESPACE:-haos}"
DB_USER="${HAOS_DB_USER:-haos}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="$REPO_ROOT/k8s/apps/home/home-assistant/templates"

for b in kubeseal python3; do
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

echo "==> Home Assistant secrets"
echo "    namespace : $NS"
echo "    seal with : $TARGET_DESC"
echo "    output    : ${OUT_DIR#"$REPO_ROOT"/}/{db-app,code-server}.sealedsecret.yaml${HAOS_IMPORT:+ + db-import}"
echo

# 0) application role of the new database (generated; basic-auth type as CNPG expects).
NS="$NS" DB_USER="$DB_USER" python3 -I -c '
import json, os, secrets
print(json.dumps({"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": "home-assistant-db-app", "namespace": os.environ["NS"]},
                  "type": "kubernetes.io/basic-auth",
                  "stringData": {"username": os.environ["DB_USER"], "password": secrets.token_hex(24)}}))
' | kubeseal "${SEAL_TARGET[@]}" --scope strict --format yaml > "$OUT_DIR/db-app.sealedsecret.yaml.tmp"

if [ "${HAOS_IMPORT:-}" = "1" ]; then
  read -rsp "Password of Postgres role '$DB_USER' on the old LXC (database homeassistant_db): " DB_PW
  echo
  [ -n "$DB_PW" ] || { echo "ERROR: empty password" >&2; exit 1; }
  printf '%s' "$DB_PW" | NS="$NS" DB_USER="$DB_USER" python3 -I -c '
import json, os, sys
pw = sys.stdin.read()
print(json.dumps({"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": "home-assistant-db-import", "namespace": os.environ["NS"]},
                  "type": "Opaque",
                  "stringData": {"username": os.environ["DB_USER"], "password": pw}}))
' | kubeseal "${SEAL_TARGET[@]}" --scope strict --format yaml > "$OUT_DIR/db-import.sealedsecret.yaml.tmp"
  unset DB_PW
fi

# 2) code-server password (generated).
NS="$NS" python3 -I -c '
import json, os, secrets
print(json.dumps({"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": "home-assistant-code-server", "namespace": os.environ["NS"]},
                  "type": "Opaque",
                  "stringData": {"PASSWORD": secrets.token_urlsafe(24)}}))
' | kubeseal "${SEAL_TARGET[@]}" --scope strict --format yaml > "$OUT_DIR/code-server.sealedsecret.yaml.tmp"

mv -f "$OUT_DIR/db-app.sealedsecret.yaml.tmp" "$OUT_DIR/db-app.sealedsecret.yaml"
[ "${HAOS_IMPORT:-}" = "1" ] && mv -f "$OUT_DIR/db-import.sealedsecret.yaml.tmp" "$OUT_DIR/db-import.sealedsecret.yaml"
mv -f "$OUT_DIR/code-server.sealedsecret.yaml.tmp" "$OUT_DIR/code-server.sealedsecret.yaml"

echo
echo "==> Done. Review and hand back for commit:"
echo "    git -C \"$REPO_ROOT\" status --short -- k8s/apps/home/home-assistant/"
echo "The database is enabled in values.yaml and starts FRESH (database.import.enabled: false)."
echo "Read the code-server password ONCE after it is deployed:"
echo "    kubectl --kubeconfig \"$KUBECONFIG_FILE\" -n $NS get secret home-assistant-code-server -o jsonpath='{.data.PASSWORD}' | base64 -d; echo"
