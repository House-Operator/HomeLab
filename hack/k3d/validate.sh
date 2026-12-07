#!/usr/bin/env bash
# validate.sh — sync the ArgoCD stack once and assert it comes up.
#
# Automated sync was stripped by patch-repo (so ArgoCD applies git exactly once
# and Kyverno's admission mutations aren't fought by self-heal). We drive a single
# wave-ordered sync here in ArgoCD "core" mode (no server login), then gate on
# per-app Health. Apps annotated `k3d-validate.homelab/expect: degraded` on their
# Application are logged and excluded from the gate (no silent passes).
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ARGOCD_OPTS='--core'
ARGOCD_NS="argocd"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-900}"   # seconds to reach Healthy
fail=0

log() { printf '\n=== %s ===\n' "$*"; }

log "sync root"
argocd app sync root --timeout 300 || true

log "wait for child Applications to materialize"
for _ in $(seq 1 30); do
  n=$(kubectl -n "$ARGOCD_NS" get applications -o name 2>/dev/null | wc -l | tr -d ' ')
  [ "$n" -gt 5 ] && break
  sleep 5
done

log "sync all apps in wave order (retry passes to settle dependencies)"
for pass in 1 2 3; do
  echo "--- sync pass $pass ---"
  # argocd syncs respecting each app's sync-waves; a couple passes resolve
  # cross-app ordering (e.g. cert-manager before its PKI).
  mapfile -t apps < <(kubectl -n "$ARGOCD_NS" get applications -o name | sed 's#application.argoproj.io/##')
  for a in "${apps[@]}"; do
    argocd app sync "$a" --async --retry-limit 3 >/dev/null 2>&1 || true
  done
  sleep 30
done

log "classify apps (gate vs expected-degraded)"
mapfile -t ALL < <(kubectl -n "$ARGOCD_NS" get applications -o name | sed 's#application.argoproj.io/##')
GATE=(); ALLOW=()
for a in "${ALL[@]}"; do
  exp=$(kubectl -n "$ARGOCD_NS" get application "$a" \
        -o jsonpath='{.metadata.annotations.k3d-validate\.homelab/expect}' 2>/dev/null || true)
  if [ "$exp" = "degraded" ] || [ "$exp" = "skip" ]; then
    ALLOW+=("$a"); else GATE+=("$a"); fi
done
echo "gated (${#GATE[@]}): ${GATE[*]}"
echo "allowlisted / not gated (${#ALLOW[@]}): ${ALLOW[*]:-none}"

log "wait for gated apps to be Healthy (timeout ${HEALTH_TIMEOUT}s)"
deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
while :; do
  pending=()
  for a in "${GATE[@]}"; do
    h=$(kubectl -n "$ARGOCD_NS" get application "$a" -o jsonpath='{.status.health.status}' 2>/dev/null || echo "")
    [ "$h" = "Healthy" ] || pending+=("$a:$h")
  done
  [ "${#pending[@]}" -eq 0 ] && { echo "all gated apps Healthy"; break; }
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "TIMEOUT — still not Healthy: ${pending[*]}"; fail=1; break
  fi
  echo "waiting (${#pending[@]} pending): ${pending[*]}"; sleep 15
done

log "smoke tests (best-effort; failures flagged)"
smoke() {  # <name> <ns> <svc> <port> <path>
  local name="$1" ns="$2" svc="$3" port="$4" path="$5" pid rc=0
  kubectl -n "$ns" port-forward "svc/$svc" "18080:$port" >/dev/null 2>&1 & pid=$!
  sleep 4
  curl -fsS -o /dev/null --max-time 10 "http://127.0.0.1:18080${path}" || rc=1
  kill "$pid" >/dev/null 2>&1 || true
  if [ "$rc" -eq 0 ]; then echo "  OK   $name"; else echo "  FAIL $name"; fail=1; fi
}
smoke argocd  "$ARGOCD_NS" argocd-server 80  /healthz        || true
smoke grafana monitoring   kube-prometheus-stack-grafana 80 /api/health || true
smoke vault   vault        vault 8200 /v1/sys/health         || true
smoke dex     dex          dex   5556 /dex/healthz            || true

if [ "$fail" -ne 0 ]; then
  log "DIAGNOSTICS (validation failed)"
  kubectl -n "$ARGOCD_NS" get applications -o wide || true
  kubectl get pods -A | grep -vE 'Running|Completed' || true
  kubectl get events -A --sort-by=.lastTimestamp | tail -60 || true
  for a in "${GATE[@]}"; do
    h=$(kubectl -n "$ARGOCD_NS" get application "$a" -o jsonpath='{.status.health.status}' 2>/dev/null || echo "")
    [ "$h" = "Healthy" ] || { echo "--- $a ($h) ---"; \
      kubectl -n "$ARGOCD_NS" get application "$a" -o jsonpath='{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}' 2>/dev/null || true; }
  done
fi

rm -f "$HERE/.bootstrap-env"
[ "$fail" -eq 0 ] && echo "VALIDATION PASSED" || echo "VALIDATION FAILED"
exit "$fail"
