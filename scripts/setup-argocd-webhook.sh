#!/usr/bin/env bash
#
# GitHub -> Argo CD push webhook for House-Operator/HomeLab.
#
#   scripts/setup-argocd-webhook.sh            # step 1: new secret -> SealedSecret + GitHub hook (INACTIVE)
#   scripts/setup-argocd-webhook.sh activate   # step 2: after Argo CD synced the secret -> activate + ping test
#
# Step 1 generates a fresh random HMAC secret IN-PROCESS (Python `secrets`) and hands
# it, over stdin only, to (a) kubeseal -> k8s/infra/controllers/argocd/manifests/webhook-github.sealedsecret.yaml
# and (b) the GitHub API, creating/updating the repo webhook (push events, JSON,
# TLS verified). It is never printed, written to disk in plaintext, or put on argv.
# The hook is left INACTIVE so GitHub doesn't send deliveries Argo CD can't verify
# yet. Re-running step 1 ROTATES the secret (hook goes inactive again until step 2).
#
# Then: commit the SealedSecret, open a PR, merge, wait for the `argocd` app to sync,
# and run step 2. It activates the hook and sends a ping: Argo CD answers 200 if the
# signature verifies, 400 ("Webhook processing failed") if the secrets differ.
#
# Argo CD v3.6.4 status codes for GitHub deliveries (util/webhook): a bad GitHub
# signature is NOT 401 — the GitHub parser returns go-playground's
# ErrHMACVerificationFailed, which Argo's handler doesn't map to 401 (it checks
# its own registry sentinel), so it falls through to 400. With NO secret set,
# Argo skips HMAC entirely and answers 200 to anything.
#
# Needs: gh (token with `repo` or `admin:repo_hook`; repo admin), python3, and for
# step 1 kubeseal + the sealing target: $KUBECONFIG_HOMELAB (default
# ~/.kube/homelab-prod.yaml) or offline KUBESEAL_CERT=/path/to/public-cert.pem.

set -euo pipefail

REPO="${GH_WEBHOOK_REPO:-House-Operator/HomeLab}"
HOOK_URL="${ARGOCD_WEBHOOK_URL:-https://argocd.ogizhelev.com/api/webhook}"
NS=argocd
SECRET_NAME=argocd-webhook-github
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO_ROOT/k8s/infra/controllers/argocd/manifests/webhook-github.sealedsecret.yaml"
KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"

need() { for b in "$@"; do command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }; done; }
need gh python3

# id of the existing hook pointing at HOOK_URL (empty if none)
hook_id() {
  gh api "repos/$REPO/hooks" --paginate --jq ".[] | select(.config.url == \"$HOOK_URL\") | .id" | head -n1
}

case "${1:-seal}" in
seal)
  need kubeseal
  if [ -n "${KUBESEAL_CERT:-}" ]; then
    [ -r "$KUBESEAL_CERT" ] || { echo "ERROR: KUBESEAL_CERT not readable: $KUBESEAL_CERT" >&2; exit 1; }
  else
    [ -f "$KUBECONFIG_FILE" ] || { echo "ERROR: kubeconfig not found: $KUBECONFIG_FILE" >&2; exit 1; }
  fi
  id="$(hook_id)"
  echo "==> Argo CD webhook for $REPO"
  echo "    hook url : $HOOK_URL ($([ -n "$id" ] && echo "existing hook $id: secret will be ROTATED" || echo "new hook"))"
  echo "    output   : ${OUT#"$REPO_ROOT"/}"
  if [ "${ARGOCD_WEBHOOK_YES:-}" != "1" ]; then
    read -rp "Type 'yes' to generate a new webhook secret: " ok
    [ "$ok" = "yes" ] || { echo "aborted"; exit 1; }
  fi
  # Secret is generated here and only ever travels over pipes (stdin) to
  # kubeseal and gh. Only paths/names go through the environment.
  REPO="$REPO" HOOK_URL="$HOOK_URL" HOOK_ID="$id" NS="$NS" SECRET_NAME="$SECRET_NAME" \
  OUT="$OUT" KUBESEAL_CERT="${KUBESEAL_CERT:-}" KUBECONFIG_FILE="$KUBECONFIG_FILE" python3 -I - <<'PY'
import json, os, secrets, subprocess, sys
e = os.environ
secret = secrets.token_hex(32)
# Children get an env without debug switches: GH_DEBUG=api / DEBUG would make gh
# log the request body (which carries the secret) to stderr.
child_env = {k: v for k, v in os.environ.items() if k not in ("GH_DEBUG", "DEBUG", "GH_TRACE")}
redact = lambda b: b.decode(errors="replace").replace(secret, "***")

manifest = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": e["SECRET_NAME"], "namespace": e["NS"],
                         "labels": {"app.kubernetes.io/part-of": "argocd"}},
            "stringData": {"secret": secret}}
if e["KUBESEAL_CERT"]:
    target = ["--cert", e["KUBESEAL_CERT"]]
else:
    target = ["--kubeconfig", e["KUBECONFIG_FILE"], "--controller-namespace", "kube-system",
              "--controller-name", "sealed-secrets-controller"]
sealed = subprocess.run(["kubeseal", *target, "--scope", "strict", "--format", "yaml"],
                        input=json.dumps(manifest).encode(), capture_output=True, env=child_env)
if sealed.returncode != 0:
    sys.exit("kubeseal failed: " + redact(sealed.stderr))
tmp = e["OUT"] + ".tmp"
with open(tmp, "wb") as f:
    f.write(sealed.stdout)

body = {"active": False, "events": ["push"],
        "config": {"url": e["HOOK_URL"], "content_type": "json", "insecure_ssl": "0", "secret": secret}}
if e["HOOK_ID"]:
    cmd = ["gh", "api", "-X", "PATCH", f"repos/{e['REPO']}/hooks/{e['HOOK_ID']}", "--input", "-", "--jq", ".id"]
else:
    body["name"] = "web"
    cmd = ["gh", "api", "-X", "POST", f"repos/{e['REPO']}/hooks", "--input", "-", "--jq", ".id"]
gh = subprocess.run(cmd, input=json.dumps(body).encode(), capture_output=True, env=child_env)
if gh.returncode != 0:
    os.remove(tmp)
    sys.exit("GitHub hook create/update failed (SealedSecret NOT written): " + redact(gh.stderr))
os.replace(tmp, e["OUT"])
print(f"    github hook {gh.stdout.decode().strip()} configured (inactive)")
PY
  echo
  echo "==> Done. Next:"
  echo "    1. commit ${OUT#"$REPO_ROOT"/} in the SAME PR as the values.yaml reference, merge it"
  echo "    2. wait until Argo CD shows the 'argocd' app Synced"
  echo "    3. $0 activate"
  ;;
activate)
  need curl
  id="$(hook_id)"
  [ -n "$id" ] || { echo "ERROR: no webhook for $HOOK_URL on $REPO — run step 1 first" >&2; exit 1; }

  # 1) Negative probe: a ping with a WRONG signature must be rejected (400). Argo CD
  #    skips HMAC entirely when it has no webhook secret and would answer 200 to
  #    anything — so a 200 from the real ping alone proves nothing.
  probe=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 -X POST "$HOOK_URL" \
    -H 'Content-Type: application/json' -H 'X-GitHub-Event: ping' \
    -H 'X-GitHub-Delivery: 00000000-0000-0000-0000-000000000000' \
    -H "X-Hub-Signature-256: sha256=$(printf '0%.0s' $(seq 64))" \
    --data '{"zen":"setup-argocd-webhook negative probe","hook_id":0}' || echo "000")
  case "$probe" in
    400) echo "probe with a bad signature: 400 — Argo CD is enforcing a webhook secret." ;;
    200) echo "FAIL — Argo CD accepted an UNSIGNED probe: it has no webhook secret yet. Merge the PR with the SealedSecret, wait for the 'argocd' app to be Synced (argocd-server restarts on the secret change), then re-run '$0 activate'. Hook left as-is." >&2; exit 1 ;;
    403) echo "FAIL — probe got 403 from Cloudflare (WAF/Bot Fight Mode/Access): allow POST /api/webhook from GitHub's hook IPs (gh api meta --jq .hooks) — see docs/ci.md." >&2; exit 1 ;;
    *)   echo "FAIL — probe got HTTP $probe (expected 400). Check Cloudflare on /api/webhook and argocd-server health." >&2; exit 1 ;;
  esac

  # 2) Real ping signed by GitHub with the hook's secret must be accepted (200).
  before=$(gh api "repos/$REPO/hooks/$id/deliveries?per_page=1" --jq '.[0].id // 0')
  gh api -X PATCH "repos/$REPO/hooks/$id" -F active=true --jq '"hook \(.id) active=\(.active) events=\(.events|join(","))"'
  gh api -X POST "repos/$REPO/hooks/$id/pings" >/dev/null
  echo "ping sent; waiting for its delivery result..."
  res=""
  for _ in $(seq 12); do
    sleep 5
    res=$(gh api "repos/$REPO/hooks/$id/deliveries?per_page=30" \
      --jq "[.[] | select(.event == \"ping\" and .id > $before and (.redelivery | not))][0] | select(. != null) | \"\(.status_code)\"" 2>/dev/null || true)
    [ -n "$res" ] && break
  done
  case "${res:-timeout}" in
    200) echo "OK — Argo CD enforces a secret (unsigned probe -> 400) and accepted GitHub's signed ping (200). Merges to main now refresh apps immediately." ;;
    403) echo "FAIL — GitHub's ping was blocked by Cloudflare (403): allow POST /api/webhook from GitHub's hook IPs (gh api meta --jq .hooks) — see docs/ci.md." >&2; exit 1 ;;
    400) echo "FAIL — Argo CD rejected GitHub's signature (400): its secret differs from the hook's. Check: the argocd-webhook-github Secret exists (SealedSecret unsealed) with label app.kubernetes.io/part-of=argocd — else Argo uses the literal reference as key; argocd-server logs say 'HMAC verification failed'. If the merged SealedSecret is the one step 1 last wrote, wait for the 'argocd' app to sync and re-run '$0 activate'; only re-run step 1 (rotation) if that file was never merged/overwritten." >&2; exit 1 ;;
    timeout) echo "FAIL — no delivery result for the new ping after 60s; check Settings → Webhooks → Recent Deliveries." >&2; exit 1 ;;
    *)   echo "FAIL — ping delivery returned HTTP $res; check Recent Deliveries and Cloudflare on /api/webhook." >&2; exit 1 ;;
  esac
  ;;
*) echo "usage: $0 [seal|activate]" >&2; exit 2 ;;
esac
