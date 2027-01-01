#!/usr/bin/env bash
#
# Creates k8s/infra/network/cf-gateway-dns-sync/manifests/credentials.sealedsecret.yaml
#
#   scripts/seal-cf-gateway-dns-sync.sh
#
# Prompts (hidden input, nothing echoed, nothing on argv, nothing written in plaintext) for:
#   CF_API_TOKEN      Cloudflare API token (Account, Zero Trust: Edit) - see the README next to the CronJob
#   CF_ACCOUNT_ID     32-character account id (dashboard URL: dash.cloudflare.com/<ACCOUNT_ID>/...)
#   PIHOLE_PASSWORD   Pi-hole app password (Settings > Web interface / API > Configure app password)
# and pipes the Secret straight into kubeseal. Needs kubeseal, python3 and $KUBECONFIG_HOMELAB
# (default ~/.kube/homelab-prod.yaml) or KUBESEAL_CERT=/path/to/public-cert.pem.

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO_ROOT/k8s/infra/network/cf-gateway-dns-sync/manifests/credentials.sealedsecret.yaml"
KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
command -v kubeseal >/dev/null || { echo "ERROR: kubeseal not found (mise install)" >&2; exit 1; }
[ -t 0 ] || { echo "ERROR: run this from an interactive terminal (values are typed in, hidden)" >&2; exit 1; }

OUT="$OUT" KUBESEAL_CERT="${KUBESEAL_CERT:-}" KUBECONFIG_FILE="$KUBECONFIG_FILE" python3 -I - <<'PY'
import getpass, json, os, re, subprocess, sys
e = os.environ
token = getpass.getpass("Cloudflare API token (hidden): ").strip()
account = getpass.getpass("Cloudflare account id (hidden): ").strip()
pihole = getpass.getpass("Pi-hole app password (hidden): ").strip()
if not re.fullmatch(r"[0-9a-f]{32}", account):
    sys.exit("account id must be 32 hex characters")
if len(token) < 30 or not pihole:
    sys.exit("token or Pi-hole password looks empty/short")
manifest = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": "cf-gateway-dns-sync-credentials", "namespace": "cf-gateway-dns-sync"},
            "stringData": {"CF_API_TOKEN": token, "CF_ACCOUNT_ID": account, "PIHOLE_PASSWORD": pihole}}
if e["KUBESEAL_CERT"]:
    target = ["--cert", e["KUBESEAL_CERT"]]
else:
    target = ["--kubeconfig", e["KUBECONFIG_FILE"], "--controller-namespace", "kube-system",
              "--controller-name", "sealed-secrets-controller"]
child_env = {k: v for k, v in os.environ.items() if k not in ("DEBUG",)}
r = subprocess.run(["kubeseal", *target, "--scope", "strict", "--format", "yaml"],
                   input=json.dumps(manifest).encode(), capture_output=True, env=child_env)
if r.returncode != 0:
    err = r.stderr.decode(errors="replace")
    for s in (token, account, pihole):
        err = err.replace(s, "***")
    sys.exit("kubeseal failed: " + err)
with open(e["OUT"] + ".tmp", "wb") as f:
    f.write(r.stdout)
os.replace(e["OUT"] + ".tmp", e["OUT"])
print("written:", e["OUT"])
PY
echo "Next: uncomment credentials.sealedsecret.yaml in manifests/kustomization.yaml, commit both, merge, see README."
