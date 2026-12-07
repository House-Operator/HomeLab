#!/usr/bin/env bash
# runner-job-started-hook.sh — GitHub Actions self-hosted runner "job started"
# hook. The runner executes it BEFORE every job; a non-zero exit fails the job
# before any workflow step runs. Unlike `if:` guards in a workflow file, a PR
# cannot remove it: on pull_request events GitHub runs the workflow file FROM THE
# PR, so only a runner-side check can stop a fork PR from executing on this host.
#
# Policy (fail closed):
#   1. Refuse any pull_request / pull_request_review* / issue_comment job whose
#      PR head repository differs from the base repository (i.e. a fork PR).
#   2. Optional: if HOOK_ALLOWED_REPOS is set (comma-separated owner/repo), refuse
#      jobs from any other repository.
#   3. If the event payload can't be read/parsed for a PR-type event, refuse.
#
# Install on the runner host (as the runner's user):
#   sudo install -o root -g root -m 0755 scripts/runner-job-started-hook.sh \
#        /opt/actions-runner-hooks/job-started.sh
#   echo 'ACTIONS_RUNNER_HOOK_JOB_STARTED=/opt/actions-runner-hooks/job-started.sh' >> <runner-dir>/.env
#   # optional: echo 'HOOK_ALLOWED_REPOS=House-Operator/HomeLab,House-Operator/bulsatcom-k8s' >> <runner-dir>/.env
#   cd <runner-dir> && sudo ./svc.sh stop && sudo ./svc.sh start
# Owned by root and not writable by the runner user, so a job can't rewrite it.
# Requires jq or python3 on the host.
set -uo pipefail

deny() { echo "::error::runner job-started hook refused this job: $*" >&2; exit 1; }

repo="${GITHUB_REPOSITORY:-}"
event="${GITHUB_EVENT_NAME:-}"
[ -n "$repo" ] && [ -n "$event" ] || deny "GITHUB_REPOSITORY/GITHUB_EVENT_NAME not set"

# 2. optional repository allowlist
if [ -n "${HOOK_ALLOWED_REPOS:-}" ]; then
  allowed=0
  IFS=',' read -r -a list <<<"$HOOK_ALLOWED_REPOS"
  for r in "${list[@]}"; do [ "$(echo "$r" | tr -d '[:space:]')" = "$repo" ] && allowed=1; done
  [ "$allowed" -eq 1 ] || deny "repository $repo is not in HOOK_ALLOWED_REPOS"
fi

# 1. fork-PR refusal for every PR-shaped event
case "$event" in
  pull_request|pull_request_review|pull_request_review_comment|issue_comment)
    f="${GITHUB_EVENT_PATH:-}"
    [ -n "$f" ] && [ -r "$f" ] || deny "event payload not readable for $event"
    if command -v jq >/dev/null 2>&1; then
      head=$(jq -r '.pull_request.head.repo.full_name // empty' "$f" 2>/dev/null) || deny "cannot parse event payload"
      is_pr_comment=$(jq -r 'if .issue.pull_request then "yes" else "no" end' "$f" 2>/dev/null) || deny "cannot parse event payload"
    elif command -v python3 >/dev/null 2>&1; then
      head=$(python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print(((d.get("pull_request") or {}).get("head") or {}).get("repo",{}).get("full_name",""))' "$f" 2>/dev/null) || deny "cannot parse event payload"
      is_pr_comment=$(python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print("yes" if (d.get("issue") or {}).get("pull_request") else "no")' "$f" 2>/dev/null) || deny "cannot parse event payload"
    else
      deny "neither jq nor python3 available to inspect the event payload"
    fi
    if [ "$event" = "issue_comment" ]; then
      # A comment on a PR can trigger jobs; the payload has no head repo, so
      # refuse PR comments outright (plain issue comments are allowed).
      [ "$is_pr_comment" = "no" ] || deny "issue_comment on a pull request is not allowed on this runner"
    else
      [ -n "$head" ] || deny "no pull_request.head.repo in payload for $event"
      [ "$head" = "$repo" ] || deny "fork pull request ($head -> $repo) may not run on this self-hosted runner"
    fi
    ;;
esac

echo "runner job-started hook: allowed $event job for $repo"
exit 0
