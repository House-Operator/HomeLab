#!/usr/bin/env bash
#
# Seal the credentials of k8s/infra/network/cf-gateway-dns-sync into templates/credentials.sealedsecret.yaml:
#   Secret `cf-gateway-dns-sync-credentials` (namespace cf-gateway-dns-sync), keys
#     CF_API_TOKEN       account-owned Cloudflare token, permission Account > Zero Trust > Edit
#     CF_ACCOUNT_ID      the Cloudflare account id (32 hex characters)
#     PIHOLE_PASSWORD    a Pi-hole v6 APP PASSWORD (Settings > Web interface / API), not the admin password
#     PIHOLE_URL         base URL of the Pi-hole v6 API (http://<address>, no trailing path)
# The pod mounts the Secret as files under /secrets (one file per key), not as environment variables.
#
# The four values are read from prompts (hidden on a terminal) or from stdin, one per line, in the order above
# (token, account id, app password, URL), handed to kubectl through
# process substitution and piped straight into kubeseal: nothing is written to disk in plaintext and nothing is
# passed on argv. Strict scope (the ciphertext only works as <namespace>/<name>). This does NOT commit.
#
# Sealing target: the cluster controller via $KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml), or offline with
# KUBESEAL_CERT=/path/to/public-cert.pem.

set -euo pipefail

KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
NS=cf-gateway-dns-sync
SECRET_NAME=cf-gateway-dns-sync-credentials

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO_ROOT/k8s/infra/network/cf-gateway-dns-sync/templates/credentials.sealedsecret.yaml"

for b in kubeseal kubectl; do
  command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }
done
if [ -n "${KUBESEAL_CERT:-}" ]; then
  [ -r "$KUBESEAL_CERT" ] || { echo "ERROR: KUBESEAL_CERT not readable: $KUBESEAL_CERT" >&2; exit 1; }
  SEAL_TARGET=(--cert "$KUBESEAL_CERT")
else
  [ -f "$KUBECONFIG_FILE" ] || { echo "ERROR: kubeconfig not found: $KUBECONFIG_FILE" >&2; exit 1; }
  SEAL_TARGET=(--kubeconfig "$KUBECONFIG_FILE" --controller-namespace kube-system --controller-name sealed-secrets-controller)
fi

ask() { # $1 = prompt, $2 = variable name; hidden on a terminal, plain line from a pipe
  if [ -t 0 ]; then read -rsp "$1: " "$2"; echo; else read -r "$2"; fi
  [ -n "${!2}" ] || { echo "ERROR: $1 is empty" >&2; exit 1; }
}

echo "==> cf-gateway-dns-sync credentials"
ask "Cloudflare API token (Account > Zero Trust > Edit)" CF_TOKEN
ask "Cloudflare account id" CF_ACCT
[[ "$CF_ACCT" =~ ^[0-9a-f]{32}$ ]] || { echo "ERROR: the account id is 32 hex characters" >&2; exit 1; }
ask "Pi-hole app password" PH_PW
ask "Pi-hole URL (http://<address>)" PH_URL
[[ "$PH_URL" =~ ^https?://[^/[:space:]]+$ ]] || { echo "ERROR: the Pi-hole URL must look like http://<address> (no path)" >&2; exit 1; }

kubectl create secret generic "$SECRET_NAME" --namespace "$NS" \
  --from-file=CF_API_TOKEN=<(printf '%s' "$CF_TOKEN") \
  --from-file=CF_ACCOUNT_ID=<(printf '%s' "$CF_ACCT") \
  --from-file=PIHOLE_PASSWORD=<(printf '%s' "$PH_PW") \
  --from-file=PIHOLE_URL=<(printf '%s' "$PH_URL") \
  --dry-run=client -o yaml \
  | kubeseal "${SEAL_TARGET[@]}" --format yaml > "$OUT.tmp"
unset CF_TOKEN CF_ACCT PH_PW PH_URL
mv "$OUT.tmp" "$OUT"

echo "    wrote ${OUT#"$REPO_ROOT"/}"
echo "==> Done. Review, commit and open a PR:  git -C \"$REPO_ROOT\" diff -- k8s/infra/network/cf-gateway-dns-sync/"
