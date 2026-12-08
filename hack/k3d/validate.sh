#!/usr/bin/env bash
# validate.sh — wait for the ArgoCD stack to come up and assert it's healthy.
#
# ArgoCD auto-syncs (we kept syncPolicy.automated): root creates the child
# Applications, which auto-sync. We don't drive sync here — pure kubectl, no
# argocd CLI/login.
#
# Gate (fails closed):
#   1. The set of child Applications ArgoCD created must EXACTLY match the
#      Applications defined in the per-app application*.yaml files (hack/lib/apps.sh — root
#      uses directory.recurse — and across all YAML documents), minus
#      `expect: skip` (patch-repo.sh removes those from the mirror). Missing AND
#      unexpected apps are failures: a root that can't render would otherwise
#      create nothing and "pass" with only itself gated.
#   2. Every non-exempt Application (incl. root) must be Sync=Synced AND
#      Health=Healthy AND have no *Error condition AND its last operation must
#      not be Running/Failed/Error. Health alone is NOT enough: ArgoCD reports an
#      app whose manifests fail to render (bad chart version, broken values) as
#      Health=Healthy / Sync=Unknown + ComparisonError (zero resources), and hook
#      results (PreSync/PostSync Jobs) only show up in .status.operationState.
#      The pass condition must hold for STABLE_POLLS consecutive polls so a
#      snapshot taken mid-hook can't pass.
# Apps annotated `k3d-validate.homelab/expect: degraded` are logged and excluded
# (hardware/external deps). Smoke tests are advisory (warn-only). The summary
# and diagnostics are rendered from the SAME final snapshot the verdict used.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
APPS_DIR="k8s/<apps|infra>/<category>/<unit>/application*.yaml"
# shellcheck source=hack/lib/apps.sh
. "$HERE/../lib/apps.sh"
ARGOCD_NS="argocd"
APPEAR_TIMEOUT="${APPEAR_TIMEOUT:-420}"   # wait for root to create all children
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-1200}"  # wait for gated apps to converge
STABLE_POLLS="${STABLE_POLLS:-2}"         # consecutive all-pass polls required
POLL_INTERVAL="${POLL_INTERVAL:-20}"
fail=0
log() { printf '\n=== %s ===\n' "$*"; }
apps() { kubectl -n "$ARGOCD_NS" get applications -o name 2>/dev/null | sed 's#.*/##'; }

# "<sync>|<health>|<opPhase>|<space-separated *Error condition types>" for one app.
appstatus() {
  local s
  s=$(kubectl -n "$ARGOCD_NS" get application "$1" \
      -o jsonpath='{.status.sync.status}|{.status.health.status}|{.status.operationState.phase}|{.status.conditions[*].type}' \
      2>/dev/null) || s="?|?|?|"
  local sync health phase conds errs="" c
  IFS='|' read -r sync health phase conds <<<"$s"
  for c in $conds; do case "$c" in *Error) errs="${errs:+$errs }$c" ;; esac; done
  printf '%s|%s|%s|%s' "${sync:-?}" "${health:-?}" "${phase:-}" "$errs"
}
# 0 when a status string (from appstatus) satisfies the gate.
st_passes() {
  local sync health phase errs
  IFS='|' read -r sync health phase errs <<<"$1"
  [ "$sync" = "Synced" ] && [ "$health" = "Healthy" ] && [ -z "$errs" ] \
    && { [ -z "$phase" ] || [ "$phase" = "Succeeded" ]; }
}

log "expected child Applications (from $APPS_DIR, minus expect: skip)"
EXPECTED=()
while IFS= read -r -d '' f; do
  while IFS= read -r name; do
    [ -n "$name" ] && [ "$name" != "---" ] && EXPECTED+=("$name")
  done < <(yq 'select(.kind == "Application" and (.metadata.annotations."k3d-validate.homelab/expect" // "") != "skip") | .metadata.name' "$REPO/$f" 2>/dev/null)
done < <(list_app_files "$REPO")
echo "expected (${#EXPECTED[@]}): ${EXPECTED[*]:-none}"
if [ "${#EXPECTED[@]}" -eq 0 ]; then echo "FAIL: no Applications found under $APPS_DIR"; fail=1; fi

missing_children() {  # expected names ArgoCD hasn't created
  local have e; have=$(apps)
  for e in "${EXPECTED[@]}"; do grep -qxF "$e" <<<"$have" || echo "$e"; done
}
unexpected_children() {  # live Applications that are neither root nor expected
  local a; while IFS= read -r a; do
    [ -n "$a" ] && [ "$a" != "root" ] || continue
    printf '%s\n' "${EXPECTED[@]}" | grep -qxF "$a" || echo "$a"
  done < <(apps)
}

log "wait for root to sync and create ALL expected children (timeout ${APPEAR_TIMEOUT}s)"
deadline=$(( $(date +%s) + APPEAR_TIMEOUT ))
while :; do
  rs=$(kubectl -n "$ARGOCD_NS" get app root -o jsonpath='{.status.sync.status}' 2>/dev/null || echo "")
  mapfile -t MISSING < <(missing_children)
  echo "root sync=${rs:-?}, missing ${#MISSING[@]}/${#EXPECTED[@]}"
  if [ "$rs" = "Synced" ] && [ "${#MISSING[@]}" -eq 0 ]; then
    echo "root synced; all ${#EXPECTED[@]} expected children present"; break
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "FAIL: after ${APPEAR_TIMEOUT}s root sync=${rs:-?}; missing children: ${MISSING[*]:-none}"
    fail=1; break
  fi
  sleep "$POLL_INTERVAL"
done
mapfile -t UNEXPECTED < <(unexpected_children)
if [ "${#UNEXPECTED[@]}" -gt 0 ]; then
  echo "FAIL: Applications not defined in $APPS_DIR: ${UNEXPECTED[*]}"; fail=1
fi

log "classify apps (gated vs expected-degraded)"
GATE=(); ALLOW=()
while IFS= read -r a; do
  [ -n "$a" ] || continue
  exp=$(kubectl -n "$ARGOCD_NS" get application "$a" \
        -o jsonpath='{.metadata.annotations.k3d-validate\.homelab/expect}' 2>/dev/null || true)
  if [ "$exp" = "degraded" ] || [ "$exp" = "skip" ]; then ALLOW+=("$a"); else GATE+=("$a"); fi
done < <(apps)
echo "gated (${#GATE[@]}): ${GATE[*]:-none}"
echo "allowlisted/not-gated (${#ALLOW[@]}): ${ALLOW[*]:-none}"
if [ "${#GATE[@]}" -eq 0 ]; then echo "FAIL: nothing to gate"; fail=1; fi

log "wait for gated apps: Synced + Healthy, no *Error, op not Running/Failed — ${STABLE_POLLS} consecutive polls (timeout ${HEALTH_TIMEOUT}s)"
declare -A STATUS=()
snapshot() { local a; for a in "$@"; do STATUS["$a"]=$(appstatus "$a"); done; }
deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
streak=0
while [ "${#GATE[@]}" -gt 0 ]; do
  snapshot "${GATE[@]}"
  pending=()
  for a in "${GATE[@]}"; do st_passes "${STATUS[$a]}" || pending+=("${a}[${STATUS[$a]}]"); done
  if [ "${#pending[@]}" -eq 0 ]; then
    streak=$((streak + 1))
    if [ "$streak" -ge "$STABLE_POLLS" ]; then echo "all ${#GATE[@]} gated apps converged (${streak} consecutive polls)"; break; fi
    echo "all gated apps pass (${streak}/${STABLE_POLLS} consecutive polls)"
  else
    streak=0
    echo "waiting (${#pending[@]}): ${pending[*]}"
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "TIMEOUT — not converged: ${pending[*]:-none (stability window not reached)}"; fail=1; break
  fi
  sleep "$POLL_INTERVAL"
done
[ "${#ALLOW[@]}" -gt 0 ] && snapshot "${ALLOW[@]}"

log "smoke tests (ADVISORY — warn only, do not fail the gate yet)"
declare -a SMOKE=()
smoke() {  # <name> <ns> <svc> <port> <path>
  local name="$1" ns="$2" svc="$3" port="$4" path="$5" pid rc=0
  kubectl -n "$ns" port-forward "svc/$svc" "18080:$port" >/dev/null 2>&1 & pid=$!
  sleep 5
  curl -fsS -o /dev/null --max-time 10 "http://127.0.0.1:18080${path}" 2>/dev/null || rc=1
  kill "$pid" >/dev/null 2>&1 || true
  wait "$pid" 2>/dev/null || true
  if [ "$rc" -eq 0 ]; then echo "  OK   $name"; SMOKE+=("$name|${path}|PASS");
  else echo "  WARN $name (advisory)"; SMOKE+=("$name|${path}|WARN"); fi
}
smoke argocd  "$ARGOCD_NS" argocd-server 80  /healthz
smoke grafana monitoring   kube-prometheus-stack-grafana 80 /api/health
smoke vault   vault        vault 8200 /v1/sys/health
smoke dex     dex          dex   5556 /dex/healthz

# ---- detailed results (stdout + GitHub Actions step summary) ----
# Rendered from the recorded STATUS snapshot, so it always agrees with the verdict.
row() {  # <app> <gated:1|0>
  local sync health phase errs
  IFS='|' read -r sync health phase errs <<<"${STATUS[$1]:-?|?||}"
  if [ "$2" = 1 ]; then
    echo "| \`$1\` | $sync | $health | ${phase:-—} | ${errs:-—} | $(st_passes "${STATUS[$1]:-?|?||}" && echo '✅ pass' || echo '❌ FAIL') |"
  else
    echo "| \`$1\` | $sync | $health | ${phase:-—} | ${errs:-—} |"
  fi
}
log "DETAILED RESULTS"
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/null}"
{
  echo "## k3d-validate — ArgoCD sync of the mocked prod replica"
  echo
  echo "Mirror: \`${CI_REF:-?}\` • expected **${#EXPECTED[@]}** • gated **${#GATE[@]}** • allowlisted **${#ALLOW[@]}** • overall **$([ "$fail" -eq 0 ] && echo '✅ PASSED' || echo '❌ FAILED')**"
  echo
  if [ "${#MISSING[@]}" -gt 0 ]; then
    echo "### ❌ Applications defined in the repo but never created"
    for m in "${MISSING[@]}"; do echo "- \`$m\`"; done
    echo
  fi
  if [ "${#UNEXPECTED[@]}" -gt 0 ]; then
    echo "### ❌ Applications created but not defined in any \`application*.yaml\`"
    for m in "${UNEXPECTED[@]}"; do echo "- \`$m\`"; done
    echo
  fi
  echo "### Gated applications (Synced + Healthy, no *Error condition, last operation Succeeded)"
  echo "| Application | Sync | Health | Last operation | Error conditions | Result |"
  echo "|---|---|---|---|---|---|"
  for a in $(printf '%s\n' "${GATE[@]}" | sort); do row "$a" 1; done
  echo
  echo "### Allowlisted — \`expect: degraded\`, not gated (hardware/external deps)"
  echo "| Application | Sync | Health | Last operation | Error conditions |"
  echo "|---|---|---|---|---|"
  for a in $(printf '%s\n' "${ALLOW[@]}" | sort); do row "$a" 0; done
  echo
  echo "### Smoke tests (advisory — HTTP reachability via port-forward)"
  echo "| Service | Path | Result |"
  echo "|---|---|---|"
  for s in "${SMOKE[@]}"; do IFS='|' read -r n p r <<<"$s"
    echo "| \`$n\` | \`$p\` | $([ "$r" = PASS ] && echo '✅ 200' || echo '⚠️ unreachable') |"
  done
} | tee -a "$SUMMARY"

if [ "$fail" -ne 0 ]; then
  log "DIAGNOSTICS (validation failed)"
  kubectl -n "$ARGOCD_NS" get applications -o wide 2>/dev/null || true
  kubectl get pods -A 2>/dev/null | grep -vE 'Running|Completed' || true
  kubectl get events -A --sort-by=.lastTimestamp 2>/dev/null | tail -50 || true
  for a in "${GATE[@]}"; do
    st_passes "${STATUS[$a]:-?|?||}" && continue
    echo "--- $a [${STATUS[$a]:-?}] ---"
    kubectl -n "$ARGOCD_NS" get application "$a" \
      -o jsonpath='{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}{.status.operationState.message}{"\n"}' 2>/dev/null || true
  done
fi

echo; [ "$fail" -eq 0 ] && echo "VALIDATION PASSED" || echo "VALIDATION FAILED"
exit "$fail"
