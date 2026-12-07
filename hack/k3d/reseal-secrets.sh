#!/usr/bin/env bash
# reseal-secrets.sh — replace every committed SealedSecret with one sealed to
# the CI sealed-secrets controller's key, carrying OBVIOUSLY-FAKE values.
#
# The committed *.sealedsecret.yaml files are encrypted to the PROD controller's
# key and can never be unsealed in CI. Instead we fetch the CI controller's cert
# (kubeseal --fetch-cert) and re-seal a mock Secret with the SAME name/namespace/
# type/labels and the SAME key names (which are plaintext in a SealedSecret) but
# junk values. The real controller then unseals them — exercising the genuine
# seal->unseal path without any real credential ever existing.
#
# Data-driven: a new *.sealedsecret.yaml is handled automatically, no edits here.
#
# Usage: reseal-secrets.sh <work-tree-dir> <cert-file>
set -euo pipefail

WORK_DIR="${1:?usage: reseal-secrets.sh <work-tree-dir> <cert-file>}"
CERT="${2:?usage: reseal-secrets.sh <work-tree-dir> <cert-file>}"

command -v yq >/dev/null || { echo "yq required" >&2; exit 1; }
command -v kubeseal >/dev/null || { echo "kubeseal required" >&2; exit 1; }

# Fake value for a given secret key — valid-enough stubs for structured keys so
# consumers that parse them don't crash; junk for the rest. Never a real secret.
fake_value_for() {
  # shellcheck disable=SC2016  # literal mosquitto passwd hash below, no expansion intended
  case "$1" in
    .dockerconfigjson) printf '{"auths":{"ghcr.io":{"username":"ci","password":"ci","auth":"Y2k6Y2k="}}}' ;;
    *.json)            printf '{}' ;;
    *.yaml|*.yml|config) printf '{}' ;;
    passwd)            printf 'ci:$7$101$cistubsaltstubsalt$cistubhashstubhashstubhashstubhashstubhashAA' ;;
    *)                 printf 'ci-mock-not-a-real-secret' ;;
  esac
}

reseal_doc() {  # <file> <docIndex> ; emits a resealed SealedSecret yaml on stdout
  local f="$1" i="$2" name ns stype plain sealed k val
  name=$(yq  "select(di==$i) | (.spec.template.metadata.name // .metadata.name)" "$f")
  ns=$(yq    "select(di==$i) | (.spec.template.metadata.namespace // .metadata.namespace)" "$f")
  stype=$(yq "select(di==$i) | (.spec.template.type // \"Opaque\")" "$f")

  plain=$(mktemp)
  name="$name" ns="$ns" stype="$stype" yq -n '
    .apiVersion = "v1" | .kind = "Secret" |
    .metadata.name = strenv(name) | .metadata.namespace = strenv(ns) |
    .type = strenv(stype) | .stringData = {}' > "$plain"
  # Preserve template labels/annotations (ArgoCD/consumer-relevant).
  yq "select(di==$i) | (.spec.template.metadata.labels // {})"       "$f" > /tmp/_lbl.yaml
  yq "select(di==$i) | (.spec.template.metadata.annotations // {})"  "$f" > /tmp/_ann.yaml
  yq -i '.metadata.labels = load("/tmp/_lbl.yaml") | .metadata.annotations = load("/tmp/_ann.yaml")' "$plain"

  while IFS= read -r k; do
    [ -n "$k" ] || continue
    val="$(fake_value_for "$k")"
    k="$k" val="$val" yq -i '.stringData[strenv(k)] = strenv(val)' "$plain"
  done < <(yq "select(di==$i) | .spec.encryptedData | keys | .[]" "$f")

  sealed=$(kubeseal --cert "$CERT" --format yaml --scope strict < "$plain")
  rm -f "$plain"
  printf '%s\n' "$sealed"
}

# Find by KIND, not filename — some SealedSecrets don't use the *.sealedsecret.yaml
# convention (e.g. threadfin's sealed-settings.yaml). Scanning by kind is also
# scalable: any new SealedSecret is caught regardless of filename.
mapfile -d '' FILES < <(grep -rl --null -E 'kind:[[:space:]]*SealedSecret' "$WORK_DIR" --include='*.yaml' --include='*.yml')
echo "reseal: found ${#FILES[@]} SealedSecret file(s) under $WORK_DIR"

for f in "${FILES[@]}"; do
  last=$(yq 'di' "$f" | tail -1)
  tmp=$(mktemp)
  for i in $(seq 0 "$last"); do
    kind=$(yq "select(di==$i) | .kind // \"\"" "$f")
    if [ "$i" -gt 0 ]; then echo "---" >> "$tmp"; fi
    if [ "$kind" = "SealedSecret" ]; then
      reseal_doc "$f" "$i" >> "$tmp"
    else
      yq "select(di==$i)" "$f" >> "$tmp"   # pass through (e.g. a bundled namespace)
    fi
  done
  mv "$tmp" "$f"
  echo "  resealed: ${f#"$WORK_DIR"/}"
done
rm -f /tmp/_lbl.yaml /tmp/_ann.yaml
echo "reseal: done"
