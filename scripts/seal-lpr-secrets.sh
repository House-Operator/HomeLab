#!/usr/bin/env bash
#
# Generate a BRAND-NEW lpr-secrets Secret for frigate-lpr (chart >= 0.1.2) and seal it
# into k8s/apps/home/lpr-management/manifests/secrets.sealedsecret.yaml.
#
# Every value is generated in-process with Python's `secrets` module, the Secret is
# piped straight to kubeseal, and NOTHING is written to disk or passed on argv in
# plaintext. Only the SealedSecret file in git is (over)written; it does NOT commit.
#
# Keys produced (consumed with secrets.delivery=files, mounted at /run/secrets/lpr):
#   SECRET_KEY        token_urlsafe(48)                (cookie signing, >=32 bytes)
#   ENCRYPTION_KEY    Fernet key (urlsafe b64 of 32 random bytes)
#   POSTGRES_PASSWORD hex(24)  -> bundled Postgres reads it as a file
#   REDIS_PASSWORD    hex(24)  -> bundled Redis reads it as a file
#   DATABASE_URL      postgresql+asyncpg://lpr:<POSTGRES_PASSWORD>@lpr-postgresql:5432/frigate_lpr
#   REDIS_URL         redis://:<REDIS_PASSWORD>@lpr-redis:6379/0
#   METRICS_TOKEN     hex(32)  -> bearer token the ServiceMonitor sends to /metrics
#   ADMIN_PASSWORD    token_urlsafe(24) (initial admin; read it once, see the end)
# Passwords are hex so they never need URL-encoding inside the URLs. Hostnames match
# the chart with release `lpr` + fullnameOverride `lpr` (Services lpr-postgresql /
# lpr-redis); user/db match the bundled Postgres (POSTGRES_USER=lpr, POSTGRES_DB=frigate_lpr).
#
# WARNING: new DB/Redis passwords only work against FRESH datastores — the bundled
# Postgres applies POSTGRES_PASSWORD only when it initialises an empty volume. Apply
# this together with deleting the lpr-management PVCs (see the PR / runbook).
#
# Sealing target: the cluster controller via $KUBECONFIG_HOMELAB (default
# ~/.kube/homelab-prod.yaml), or offline with KUBESEAL_CERT=/path/to/public-cert.pem.

set -euo pipefail

KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
NS="${LPR_NAMESPACE:-lpr-management}"
SECRET_NAME=lpr-secrets
RELEASE_FULLNAME="${LPR_FULLNAME:-lpr}"   # = chart fullnameOverride

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO_ROOT/k8s/apps/home/lpr-management/manifests/secrets.sealedsecret.yaml"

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

echo "==> New lpr-secrets for frigate-lpr"
echo "    namespace : $NS"
echo "    seal with : $TARGET_DESC"
echo "    output    : ${OUT#"$REPO_ROOT"/}"
echo "    This REPLACES every value (DB/Redis passwords, app keys, admin password)."
echo "    The existing Postgres/Redis data must be wiped for the new passwords to work."
if [ "${LPR_SEAL_YES:-}" != "1" ]; then
  read -rp "Type 'yes' to generate and seal brand-new secrets: " ok
  [ "$ok" = "yes" ] || { echo "aborted"; exit 1; }
fi

# Generate + build the Secret entirely in-process; stdout goes straight to kubeseal.
NS="$NS" SECRET_NAME="$SECRET_NAME" FULLNAME="$RELEASE_FULLNAME" python3 -I -c '
import base64, json, os, secrets
ns, name, full = os.environ["NS"], os.environ["SECRET_NAME"], os.environ["FULLNAME"]
db_pw, redis_pw = secrets.token_hex(24), secrets.token_hex(24)
data = {
    "SECRET_KEY": secrets.token_urlsafe(48),
    "ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
    "POSTGRES_PASSWORD": db_pw,
    "REDIS_PASSWORD": redis_pw,
    "DATABASE_URL": f"postgresql+asyncpg://lpr:{db_pw}@{full}-postgresql:5432/frigate_lpr",
    "REDIS_URL": f"redis://:{redis_pw}@{full}-redis:6379/0",
    "METRICS_TOKEN": secrets.token_hex(32),
    "ADMIN_PASSWORD": secrets.token_urlsafe(24),
}
print(json.dumps({"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": name, "namespace": ns},
                  "type": "Opaque", "stringData": data}))
' | kubeseal "${SEAL_TARGET[@]}" --scope strict --format yaml > "$OUT.tmp"

mv -f "$OUT.tmp" "$OUT"
echo "    sealed keys: $(python3 -I -c 'import sys,re;print(" ".join(sorted(re.findall(r"^    ([A-Z_]+):", open(sys.argv[1]).read(), re.M))))' "$OUT")"
echo
echo "==> Done. Review, then hand back for commit:"
echo "    git -C \"$REPO_ROOT\" diff --stat -- k8s/apps/home/lpr-management/"
echo "After the redeploy, read the initial admin password ONCE:"
echo "    kubectl --kubeconfig \"$KUBECONFIG_FILE\" -n $NS get secret $SECRET_NAME -o jsonpath='{.data.ADMIN_PASSWORD}' | base64 -d; echo"
