#!/usr/bin/env bash
# Shared helper: the set of Argo CD Application files root syncs.
#
# Mirrors root's include glob (k8s/clusters/prod/root.yaml):
#   {clusters/prod/project.yaml,apps/*/*/application*.yaml,infra/*/*/application*.yaml}
# i.e. one unit per k8s/<apps|infra>/<category>/<unit>/ directory, holding
# application.yaml and optional application-<x>.yaml family members.
# hack/lint/conventions.py fails a PR whose tree would make this list and the
# root glob disagree (e.g. an application*.yaml at any other depth).
#
# Usage (source it):  . hack/lib/apps.sh; list_app_files <repo-root>
# Prints repo-relative paths, NUL-separated, sorted.

list_app_files() {
  local root="${1:-.}"
  (cd "$root" && find k8s/apps k8s/infra -mindepth 3 -maxdepth 3 -type f -name 'application*.yaml' -print0 2>/dev/null | sort -z)
}
