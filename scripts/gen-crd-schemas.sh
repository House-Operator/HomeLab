#!/usr/bin/env bash
# gen-crd-schemas.sh — convert CustomResourceDefinition YAML into kubeconform
# JSON schemas under hack/crd-schemas/, for custom resources that are NOT in the
# datreeio CRDs-catalog. The pr-validate.yaml `kubernetes` job reads these via
#   -schema-location 'hack/crd-schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
# and runs WITHOUT -ignore-missing-schemas, so any unresolved custom kind fails
# the check — add its schema here to fix it.
#
# Usage:
#   scripts/gen-crd-schemas.sh <crd.yaml | https://…/crd.yaml> [more…]
#
# Today the catalog + default schemas cover every kind in k8s/ (only upstream
# CustomResourceDefinition bundles are intentionally -skip'd), so this dir is
# empty. Use this when you introduce a CR whose kind the catalog lacks.
set -euo pipefail

OUT="$(cd "$(dirname "$0")/.." && pwd)/hack/crd-schemas"
mkdir -p "$OUT"
command -v python3 >/dev/null || { echo "python3 required" >&2; exit 1; }
python3 -c 'import yaml' 2>/dev/null || pip install --quiet pyyaml

[ "$#" -ge 1 ] || { echo "usage: $0 <crd.yaml|URL> [more…]" >&2; exit 2; }

for src in "$@"; do
  case "$src" in
    http*://*) f="$(mktemp)"; curl -sSfL "$src" -o "$f" ;;
    *)         f="$src" ;;
  esac
  python3 - "$f" "$OUT" <<'PY'
import sys, os, json, yaml
src, out = sys.argv[1], sys.argv[2]
n = 0
for doc in yaml.safe_load_all(open(src, encoding="utf-8")):
    if not doc or doc.get("kind") != "CustomResourceDefinition":
        continue
    kind = doc["spec"]["names"]["kind"]
    for v in doc["spec"].get("versions", []):
        schema = (v.get("schema") or {}).get("openAPIV3Schema")
        if not schema:
            continue
        path = os.path.join(out, f"{kind}_{v['name']}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(schema, fh, indent=2)
        print("wrote", os.path.relpath(path))
        n += 1
if n == 0:
    print(f"warning: no CRD schemas extracted from {src}", file=sys.stderr)
PY
done
