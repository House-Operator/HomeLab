#!/usr/bin/env bash
#
# Re-seal Frigate's SealedSecrets for the in-cluster MQTT + single RTSP URL change.
#
# What it does:
#   1. Builds rtsp://<user>:<url-encoded-password>@<host:port> and seals it as the
#      single key FRIGATE_RTSP_URL, merged into credentials.sealedsecret.yaml.
#   2. (optional) Re-seals FRIGATE_MQTT_PASSWORD so it matches the mosquitto `mqtt` user.
#   3. Re-seals the whole config.yaml into config.sealedsecret.yaml.
#
# Secrets are read interactively (hidden), URL-encoded in-process, piped straight to
# kubeseal, and never written to disk or passed as command-line arguments.
#
# It only edits the two SealedSecret files in git; it does NOT commit or push.

set -euo pipefail

# ---- settings (override via env if needed) --------------------------------
KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
NS=frigate
SECRET_NAME=frigate-credentials

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CRED_FILE="$REPO_ROOT/k8s/apps/media/frigate/credentials.sealedsecret.yaml"
CONF_SEALED="$REPO_ROOT/k8s/apps/media/frigate/config.sealedsecret.yaml"

# ---- preflight ------------------------------------------------------------
for b in kubeseal kubectl yq python3; do
  command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }
done
[ -f "$KUBECONFIG_FILE" ] || { echo "ERROR: kubeconfig not found: $KUBECONFIG_FILE" >&2; exit 1; }
[ -f "$CRED_FILE" ]       || { echo "ERROR: credentials file not found: $CRED_FILE" >&2; exit 1; }

# strict-scope raw seal for a single key of this secret
seal_raw() { # $1 = plaintext value (via stdin instead, to keep it off argv)
  kubeseal --kubeconfig "$KUBECONFIG_FILE" --raw \
    --namespace "$NS" --name "$SECRET_NAME"
}

urlencode() { # reads stdin, prints percent-encoded (reserved chars escaped)
  python3 -I -c 'import sys,urllib.parse; sys.stdout.write(urllib.parse.quote(sys.stdin.read(), safe=""))'
}

echo "==> Frigate SealedSecret re-seal"
echo "    kubeconfig : $KUBECONFIG_FILE"
echo "    credentials: ${CRED_FILE#"$REPO_ROOT"/}"
echo "    config     : ${CONF_SEALED#"$REPO_ROOT"/}"
echo

# ---- 1. FRIGATE_RTSP_URL --------------------------------------------------
read -rp "RTSP username [admin2]: " RTSP_USER
RTSP_USER="${RTSP_USER:-admin2}"
read -rp "RTSP host:port [cams.ogizhelev.com:554]: " RTSP_HOSTPORT
RTSP_HOSTPORT="${RTSP_HOSTPORT:-cams.ogizhelev.com:554}"
read -rsp "RTSP password: " RTSP_PASS; echo
[ -n "$RTSP_PASS" ] || { echo "ERROR: empty RTSP password" >&2; exit 1; }

RTSP_PASS_ENC="$(printf '%s' "$RTSP_PASS" | urlencode)"
RTSP_URL="rtsp://${RTSP_USER}:${RTSP_PASS_ENC}@${RTSP_HOSTPORT}"

CT="$(printf '%s' "$RTSP_URL" | seal_raw)"
export CT
yq -i '.spec.encryptedData.FRIGATE_RTSP_URL = strenv(CT)' "$CRED_FILE"
unset CT RTSP_PASS RTSP_PASS_ENC RTSP_URL
echo "    sealed FRIGATE_RTSP_URL -> credentials.sealedsecret.yaml"
echo

# ---- 2. (optional) FRIGATE_MQTT_PASSWORD ----------------------------------
read -rp "Also (re)seal FRIGATE_MQTT_PASSWORD to match the mosquitto 'mqtt' user? [y/N]: " DO_MQTT
if [[ "$DO_MQTT" =~ ^[yY]$ ]]; then
  read -rsp "mqtt user password: " MQTT_PASS; echo
  [ -n "$MQTT_PASS" ] || { echo "ERROR: empty mqtt password" >&2; exit 1; }
  CT="$(printf '%s' "$MQTT_PASS" | seal_raw)"
  export CT
  yq -i '.spec.encryptedData.FRIGATE_MQTT_PASSWORD = strenv(CT)' "$CRED_FILE"
  unset CT MQTT_PASS
  echo "    sealed FRIGATE_MQTT_PASSWORD -> credentials.sealedsecret.yaml"
  echo
fi

# ---- 3. re-seal config.yaml ----------------------------------------------
read -rp "Path to your edited plaintext config.yaml: " CONF_PLAIN
CONF_PLAIN="${CONF_PLAIN/#\~/$HOME}"
[ -f "$CONF_PLAIN" ] || { echo "ERROR: not found: $CONF_PLAIN" >&2; exit 1; }

kubectl create secret generic frigate-config --namespace "$NS" \
  --from-file=config.yaml="$CONF_PLAIN" --dry-run=client -o yaml \
| kubeseal --kubeconfig "$KUBECONFIG_FILE" --format yaml > "$CONF_SEALED"
echo "    re-sealed config.yaml -> config.sealedsecret.yaml"
echo

echo "==> Done. Review, then hand back for commit:"
echo "    git -C \"$REPO_ROOT\" diff -- k8s/apps/media/frigate/"
