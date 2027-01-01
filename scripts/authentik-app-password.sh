#!/usr/bin/env bash
#
# Create (or rotate) an authentik APP PASSWORD for a user, e.g. for the Frigate iOS app that sends a custom
# `Authorization: Basic ...` header to a tool behind the authentik proxy outpost (docs/access.md).
#
# The secret never appears on the terminal: the script creates the token inside the authentik server pod
# (`ak shell`, uses your kubeconfig, no browser login needed), builds the header value and copies it to the
# clipboard (macOS pbcopy / wl-copy / xclip). An existing token with the same identifier is DELETED first, so
# running it again rotates the password and the old one stops working at once.
#
#   scripts/authentik-app-password.sh [-u <authentik username>] [-i <token identifier>] [--print]
#   scripts/authentik-app-password.sh --delete [-i <token identifier>]
#
#   -u  authentik user that owns the token (default: ogizhelev)
#   -i  token identifier (default: frigate-ios); list them in authentik: Directory > Tokens and App passwords
#   --print   print the header value instead of copying it (it is a credential: do not paste it anywhere public)
#   --delete  only delete the token (revoke the app's access)
#
# In the app set the custom header   Authorization: Basic <the copied value>
# Test:  curl -i -H "Authorization: Basic <value>" https://frigate.lan/api/version
#
# Kubeconfig: $KUBECONFIG_HOMELAB (default ~/.kube/homelab-prod.yaml).

set -euo pipefail

user=ogizhelev
ident=frigate-ios
mode=create
print=0
while [ $# -gt 0 ]; do
  case "$1" in
    -u) user="${2:?-u needs a value}"; shift 2 ;;
    -i) ident="${2:?-i needs a value}"; shift 2 ;;
    --print) print=1; shift ;;
    --delete) mode=delete; shift ;;
    -h | --help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done

# The values are pasted into Python source: allow only safe characters.
re='^[A-Za-z0-9._@-]+$'
[[ "$user" =~ $re ]] || { echo "ERROR: user '$user' has characters outside [A-Za-z0-9._@-]" >&2; exit 2; }
[[ "$ident" =~ $re ]] || { echo "ERROR: identifier '$ident' has characters outside [A-Za-z0-9._@-]" >&2; exit 2; }
for b in kubectl base64; do
  command -v "$b" >/dev/null 2>&1 || { echo "ERROR: '$b' not found in PATH" >&2; exit 1; }
done

export KUBECONFIG="${KUBECONFIG_HOMELAB:-$HOME/.kube/homelab-prod.yaml}"
ak() { kubectl -n authentik exec deploy/authentik-server -- ak shell -c "$1"; }

if [ "$mode" = delete ]; then
  ak "
from authentik.core.models import Token
print('RESULT deleted', Token.objects.filter(identifier='$ident').delete()[0])
" | sed -n 's/^RESULT //p'
  exit 0
fi

out="$(ak "
from authentik.core.models import Token, TokenIntents, User
u = User.objects.get(username='$user')
Token.objects.filter(identifier='$ident').delete()
t = Token.objects.create(identifier='$ident', user=u, intent=TokenIntents.INTENT_APP_PASSWORD,
                         expiring=False, description='App password ($ident)')
print('RESULT ' + t.key)
")"
key="$(printf '%s\n' "$out" | sed -n 's/^RESULT //p' | tail -n 1)"
[ -n "$key" ] || { echo "ERROR: authentik did not return a token (does user '$user' exist?)" >&2; exit 1; }

header="$(printf '%s' "$user:$key" | base64 | tr -d '\n')"
unset key out

if [ "$print" = 1 ]; then
  printf '%s\n' "$header"
elif command -v pbcopy >/dev/null 2>&1; then
  printf '%s' "$header" | pbcopy
  echo "Copied to the clipboard: the value for  Authorization: Basic <value>  (token '$ident' of '$user'; the old one, if any, is revoked)."
elif command -v wl-copy >/dev/null 2>&1; then
  printf '%s' "$header" | wl-copy
  echo "Copied to the clipboard (wl-copy)."
elif command -v xclip >/dev/null 2>&1; then
  printf '%s' "$header" | xclip -selection clipboard
  echo "Copied to the clipboard (xclip)."
else
  echo "No clipboard tool found; re-run with --print." >&2
  exit 1
fi
