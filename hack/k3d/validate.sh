#!/usr/bin/env bash
# validate.sh — wait for the ArgoCD stack to come up and assert it's healthy.
#
# ArgoCD auto-syncs (we kept syncPolicy.automated): root creates the child
# Applications, which auto-sync. We don't drive sync here — pure kubectl, no
# argocd CLI/login. Gate = every non-exempt Application reaches Health=Healthy.
# Apps annotated `k3d-validate.homelab/expect: degraded` (or `skip`) are logged
# and excluded (no silent passes). Smoke tests are advisory (warn-only) for now.
set -uo pipefail

ARGOCD_NS="argocd"
APPEAR_TIMEOUT="${APPEAR_TIMEOUT:-420}"   # wait for children to be created
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-1200}"  # wait for gated apps to be Healthy
fail=0
log() { printf '\n=== %s ===\n' "$*"; }
apps() { kubectl -n "$ARGOCD_NS" get applications -o name 2>/dev/null | sed 's#.*/##'; }

log "wait for child Applications to materialize (root auto-sync)"
deadline=$(( $(date +%s) + APPEAR_TIMEOUT ))
while :; do
  n=$(apps | grep -vc '^root$' || true)
  echo "child apps: $n"
  [ "$n" -gt 10 ] && break
  if [ "$(date +%s)" -ge "$deadline" ]; then echo "TIMEOUT waiting for children"; fail=1; break; fi
  sleep 15
done

log "classify apps (gated vs expected-degraded/skip)"
GATE=(); ALLOW=()
while IFS= read -r a; do
  [ -n "$a" ] || continue
  exp=$(kubectl -n "$ARGOCD_NS" get application "$a" \
        -o jsonpath='{.metadata.annotations.k3d-validate\.homelab/expect}' 2>/dev/null || true)
  if [ "$exp" = "degraded" ] || [ "$exp" = "skip" ]; then ALLOW+=("$a"); else GATE+=("$a"); fi
done < <(apps)
echo "gated (${#GATE[@]}): ${GATE[*]:-none}"
echo "allowlisted/not-gated (${#ALLOW[@]}): ${ALLOW[*]:-none}"

log "wait for gated apps to be Healthy (timeout ${HEALTH_TIMEOUT}s)"
deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
while :; do
  pending=()
  for a in "${GATE[@]}"; do
    h=$(kubectl -n "$ARGOCD_NS" get application "$a" -o jsonpath='{.status.health.status}' 2>/dev/null || echo "")
    [ "$h" = "Healthy" ] || pending+=("$a:${h:-?}")
  done
  [ "${#pending[@]}" -eq 0 ] && { echo "all ${#GATE[@]} gated apps Healthy"; break; }
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "TIMEOUT — not Healthy: ${pending[*]}"; fail=1; break
  fi
  echo "waiting (${#pending[@]}): ${pending[*]}"; sleep 20
done

log "smoke tests (ADVISORY — warn only, do not fail the gate yet)"
smoke() {  # <name> <ns> <svc> <port> <path>
  local name="$1" ns="$2" svc="$3" port="$4" path="$5" pid rc=0
  kubectl -n "$ns" port-forward "svc/$svc" "18080:$port" >/dev/null 2>&1 & pid=$!
  sleep 5
  curl -fsS -o /dev/null --max-time 10 "http://127.0.0.1:18080${path}" 2>/dev/null || rc=1
  kill "$pid" >/dev/null 2>&1 || true
  [ "$rc" -eq 0 ] && echo "  OK   $name" || echo "  WARN $name (advisory)"
}
smoke argocd  "$ARGOCD_NS" argocd-server 80  /healthz
smoke grafana monitoring   kube-prometheus-stack-grafana 80 /api/health
smoke vault   vault        vault 8200 /v1/sys/health
smoke dex     dex          dex   5556 /dex/healthz

if [ "$fail" -ne 0 ]; then
  log "DIAGNOSTICS (validation failed)"
  kubectl -n "$ARGOCD_NS" get applications -o wide 2>/dev/null || true
  kubectl get pods -A 2>/dev/null | grep -vE 'Running|Completed' || true
  kubectl get events -A --sort-by=.lastTimestamp 2>/dev/null | tail -50 || true
  for a in "${GATE[@]}"; do
    h=$(kubectl -n "$ARGOCD_NS" get application "$a" -o jsonpath='{.status.health.status}' 2>/dev/null || echo "")
    [ "$h" = "Healthy" ] || { echo "--- $a ($h) ---"; \
      kubectl -n "$ARGOCD_NS" get application "$a" \
        -o jsonpath='{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}' 2>/dev/null || true; }
  done
fi

[ "$fail" -eq 0 ] && echo "VALIDATION PASSED" || echo "VALIDATION FAILED"
exit "$fail"
