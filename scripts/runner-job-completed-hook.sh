#!/usr/bin/env bash
# runner-job-completed-hook.sh — GitHub Actions self-hosted runner "job completed"
# hook. The runner executes it AFTER every job, whatever its result (also after an
# OOM-killed step: the runner service itself survives and still reports the end).
#
# Why: the gh-runner LXC has little RAM and /tmp is a tmpfs, so Renovate's
# container leftovers (containerbase tool cache, clones) count against memory and
# a killed job never cleans up after itself. This reclaims them between jobs.
#
# Renovate runs as an unprivileged user inside its container, so what it leaves is
# owned by that user, not by the runner; those files are removed from inside the
# (already pulled) image as root. The runner user is in the `docker` group.
#
# Best effort and never fails the job: a failing hook would turn a green job red.
# Root-owned and not writable by the runner user, so a PR cannot rewrite it.
#
# Install (done by the bootstrap `runner` phase; by hand):
#   sudo install -o root -g root -m 0755 scripts/runner-job-completed-hook.sh \
#        /opt/actions-runner-hooks/job-completed.sh
#   echo 'ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/opt/actions-runner-hooks/job-completed.sh' >> <runner-dir>/.env
#   cd <runner-dir> && sudo ./svc.sh stop && sudo ./svc.sh start
set -uo pipefail

# Where renovate.yaml mounts the container's /tmp (runner.temp/renovate-tmp), plus the
# tmpfs paths the default `/tmp:/tmp` mount used before.
dirs=("${RUNNER_TEMP:-/opt/runner/_work/_temp}/renovate-tmp" /tmp/containerbase /tmp/renovate)

image=""
if command -v docker >/dev/null 2>&1; then
  image="$(timeout 20 docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
    | awk '/^ghcr\.io\/renovatebot\/renovate:/ {print; exit}' || true)"
fi

for d in "${dirs[@]}"; do
  [ -d "$d" ] || continue
  # contents only: renovate-tmp itself is the bind-mount source for the next job
  case "$d" in
    */renovate-tmp) find "$d" -mindepth 1 -delete 2>/dev/null || true ;;
    *) rm -rf "$d" 2>/dev/null || true ;;
  esac
  [ -e "$d" ] || continue
  # something is left, owned by the container user: remove it as root in the image
  [ -n "$image" ] || continue
  parent="$(dirname "$d")"
  name="$(basename "$d")"
  if [ "$name" = renovate-tmp ]; then
    script='find /p/renovate-tmp -mindepth 1 -delete'
  else
    script="rm -rf /p/$name"
  fi
  timeout 120 docker run --rm --user 0 --entrypoint sh -v "$parent:/p" "$image" -c "$script" \
    >/dev/null 2>&1 || true
done

# Dangling images only (a re-tagged image leaves its old layers behind); tagged ones
# stay so the next Renovate run does not re-pull ~1 GB.
if command -v docker >/dev/null 2>&1; then
  timeout 60 docker image prune -f >/dev/null 2>&1 || true
  timeout 60 docker builder prune -f >/dev/null 2>&1 || true
fi

exit 0
