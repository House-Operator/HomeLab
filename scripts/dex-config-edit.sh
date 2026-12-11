#!/usr/bin/env bash
#
# Edit the Dex configuration that lives ONLY in the cluster (SealedSecret `dex-config`, key config.yaml) and
# re-seal it — without ever writing plaintext to disk or argv. Run it with an ADMIN kubeconfig.
#
#   dex-config-edit.sh show
#       Print how the GitHub connector selects orgs/teams and which static clients exist
#       (client ids + redirect URIs only — no secrets).
#
#   dex-config-edit.sh ensure-team <github-team-slug>
#       Make the GitHub connector emit the group "<org>:<slug>" (needed for every team in
#       access/access.yaml). No-op when Dex already emits all teams. Re-seals dex-config if it changed.
#
#   dex-config-edit.sh add-client <client-id> <redirect-uri> <namespace> <secret-name> --out <file> [--name "Display name"]
#       Add (or reuse) a Dex static client, re-seal dex-config, and seal the consumer's Secret
#       (<namespace>/<secret-name>: client-secret + a fresh cookie-secret for oauth2-proxy) into <file>.
#       An existing client keeps its secret and only gains the redirect URI if missing.
#
# After a change: commit the re-sealed files, merge, then restart Dex (config changes do not roll pods):
#   kubectl -n dex rollout restart deploy/dex
#
# Env: KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml; admin rights needed to read the Secret),
#      KUBESEAL_CERT (seal offline with this cert instead of asking the controller),
#      DEX_ORG (default House-Operator), DEX_NAMESPACE (default dex).
# Plaintext lives only in memory and in stdin pipes to kubeseal. This script does NOT commit.

set -euo pipefail

KUBECONFIG_FILE="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
DEX_NS="${DEX_NAMESPACE:-dex}"
DEX_ORG="${DEX_ORG:-House-Operator}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEX_SEALED="$REPO_ROOT/k8s/apps/auth/dex/manifests/dex-config.sealedsecret.yaml"

usage() { sed -n '3,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }

[ $# -ge 1 ] || usage
CMD="$1"; shift
case "$CMD" in
  show) [ $# -eq 0 ] || usage ;;
  ensure-team) [ $# -eq 1 ] || usage ;;
  add-client) [ $# -ge 4 ] || usage ;;
  -h|--help) usage 0 ;;
  *) usage ;;
esac

for b in kubectl kubeseal python3; do
  command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }
done
if [ -n "${KUBESEAL_CERT:-}" ]; then
  [ -r "$KUBESEAL_CERT" ] || { echo "ERROR: KUBESEAL_CERT not readable: $KUBESEAL_CERT" >&2; exit 1; }
  export SEAL_ARGS="--cert $KUBESEAL_CERT"
else
  [ -f "$KUBECONFIG_FILE" ] || { echo "ERROR: kubeconfig not found: $KUBECONFIG_FILE" >&2; exit 1; }
  export SEAL_ARGS="--kubeconfig $KUBECONFIG_FILE --controller-namespace kube-system --controller-name sealed-secrets-controller"
fi
export DEX_ORG DEX_NS DEX_SEALED

# The Python reads the live Secret from stdin, edits the config in memory, and pipes JSON Secrets to kubeseal.
PY='
import base64, json, os, secrets, subprocess, sys
import yaml

cmd, args = sys.argv[1], sys.argv[2:]
org = os.environ["DEX_ORG"]
secret = json.load(sys.stdin)
cfg = yaml.safe_load(base64.b64decode(secret["data"]["config.yaml"]))
changed = False


def seal(name, namespace, string_data, out_path):
    doc = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": namespace},
           "type": "Opaque", "stringData": string_data}
    tmp = out_path + ".tmp"
    with open(tmp, "w") as out:
        subprocess.run(["kubeseal", *os.environ["SEAL_ARGS"].split(), "--scope", "strict", "--format", "yaml"],
                       input=json.dumps(doc).encode(), stdout=out, check=True)
    os.replace(tmp, out_path)
    shown = os.path.relpath(out_path)
    if shown.startswith(".."):
        shown = out_path
    print(f"sealed {namespace}/{name} -> {shown}")


def github():
    for c in cfg.get("connectors") or []:
        if c.get("type") == "github":
            return c.setdefault("config", {})
    sys.exit("ERROR: no github connector in the Dex config")


def show():
    g = github()
    print("github connector:")
    print("  loadAllGroups:", g.get("loadAllGroups", False))
    print("  teamNameField:", g.get("teamNameField", "name (default)"))
    for o in g.get("orgs") or []:
        print("  org:", o.get("name"), "teams:", o.get("teams", "<no filter>"))
    print("static clients:")
    for c in cfg.get("staticClients") or []:
        print("  -", c.get("id"), c.get("redirectURIs"))


def ensure_team(slug):
    global changed
    g = github()
    if g.get("loadAllGroups"):
        print("loadAllGroups is on: Dex already emits every team; nothing to do")
        return
    for o in g.get("orgs") or []:
        if o.get("name") != org:
            continue
        if "teams" not in o:
            print(f"org {org} has no teams filter: Dex already emits all of the user'"'"'s teams; nothing to do")
            return
        if slug in o["teams"]:
            print(f"team {slug} already listed")
            return
        o["teams"].append(slug)
        changed = True
        print(f"added team {slug} to org {org}")
        return
    sys.exit(f"ERROR: org {org} not found in the github connector (see: show)")


def add_client(client_id, redirect, namespace, secret_name, out, display):
    global changed
    clients = cfg.setdefault("staticClients", [])
    client = next((c for c in clients if c.get("id") == client_id), None)
    if client is None:
        client = {"id": client_id, "name": display or client_id, "secret": secrets.token_urlsafe(32),
                  "redirectURIs": [redirect]}
        clients.append(client)
        changed = True
        print(f"added client {client_id}")
    elif redirect not in client.setdefault("redirectURIs", []):
        client["redirectURIs"].append(redirect)
        changed = True
        print(f"client {client_id} exists; added redirect URI")
    else:
        print(f"client {client_id} already configured")
    seal(secret_name, namespace,
         {"client-secret": client["secret"], "cookie-secret": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()},
         out)


if cmd == "show":
    show()
elif cmd == "ensure-team":
    ensure_team(args[0])
elif cmd == "add-client":
    out, display, pos = None, None, []
    it = iter(args)
    for a in it:
        if a == "--out":
            out = next(it)
        elif a == "--name":
            display = next(it)
        else:
            pos.append(a)
    if len(pos) != 4 or not out:
        sys.exit("usage: add-client <client-id> <redirect-uri> <namespace> <secret-name> --out <file> [--name N]")
    add_client(*pos, out, display)

if changed:
    seal("dex-config", os.environ["DEX_NS"], {"config.yaml": yaml.safe_dump(cfg, sort_keys=False)}, os.environ["DEX_SEALED"])
    print("NEXT: commit the re-sealed file(s), merge, then: kubectl -n dex rollout restart deploy/dex")
'

kubectl --kubeconfig "$KUBECONFIG_FILE" -n "$DEX_NS" get secret dex-config -o json \
  | python3 -I -c "$PY" "$CMD" "$@"
