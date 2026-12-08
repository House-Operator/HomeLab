#!/usr/bin/env python3
"""Enforce k8s/CONVENTIONS.md (one directory per app). Run: python3 -I hack/lint/conventions.py

Structural rules (each failure names the file and the rule):
  layout    every application*.yaml sits at k8s/<apps|infra>/<category>/<unit>/, and no other
            file anywhere under k8s/ is an Argo CD Application (except clusters/prod/root.yaml)
  name      metadata.name == <unit> (application.yaml) or <unit>-<x> (application-<x>.yaml); unique
  root      root.yaml's include glob is exactly ROOT_INCLUDE (mirrored by hack/k3d/src/k3d_ci/repository.py)
  guards    finalizer resources-finalizer.argocd.argoproj.io + sync-options Prune=false,Delete=false
  scope     HomeLab sources (path, $values/…) stay inside the unit directory
  manifests raw manifests live in manifests*/ (unit root holds only application*/values*/docs,
            or a local Helm chart)
  revision  external sources pin a release version, never a branch/HEAD
  pins      F3 (`sha:`) pins: comment digest == sha value
Exceptions: hack/lint/allowlist.yaml (rule + file + reason; stale entries fail too).
"""
import glob, os, re, sys
import yaml

ROOT_INCLUDE = "{clusters/prod/project.yaml,apps/*/*/application*.yaml,infra/*/*/application*.yaml}"
HOMELAB = "https://github.com/House-Operator/HomeLab.git"
VERSION = re.compile(r"^v?\d+\.\d+\.\d+([-+][0-9A-Za-z.-]+)?$")
UNIT_FILE = re.compile(r"^k8s/(apps|infra)/[a-z0-9-]+/([a-z0-9-]+)/application(?:-([a-z0-9-]+))?\.yaml$")
ROOT_OK = {"application.yaml", "values.yaml", "README.md", "Chart.yaml", ".helmignore"}

os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
allow = yaml.safe_load(open("hack/lint/allowlist.yaml")) or []
used, errors = set(), []

def err(rule, path, msg):
    for i, a in enumerate(allow):
        if a["rule"] == rule and a["file"] == path:
            used.add(i); return
    errors.append(f"{path}: [{rule}] {msg}")

def docs(path):
    try:
        return [d for d in yaml.safe_load_all(open(path)) if isinstance(d, dict)]
    except yaml.YAMLError:
        return None  # Helm templates etc.; the yaml/kubeconform jobs own syntax

# --- layout: find every Application under k8s/ ---
names = {}
for path in sorted(glob.glob("k8s/**/*.y*ml", recursive=True)):
    base = os.path.basename(path)
    ds = docs(path) if "/templates/" not in path else []
    is_app = any(d.get("kind") == "Application" for d in ds or [])
    if path == "k8s/clusters/prod/root.yaml":
        continue
    if base.startswith("application") and base.endswith(".yaml") or is_app:
        m = UNIT_FILE.match(path)
        if not m:
            err("layout", path, "Applications must be k8s/<apps|infra>/<category>/<unit>/application[-<x>].yaml")
            continue
        unit, member = m.group(2), m.group(3)
        apps = [d for d in ds or [] if d.get("kind") == "Application"]
        if len(apps) != 1 or len(ds) != 1:
            err("layout", path, "must contain exactly one document, an Application"); continue
        app = apps[0]; meta = app.get("metadata", {}); spec = app.get("spec", {})
        want = unit if member is None else f"{unit}-{member}"
        if meta.get("name") != want:
            err("name", path, f"metadata.name {meta.get('name')!r} must be {want!r}")
        if meta.get("name") in names:
            err("name", path, f"duplicate Application name (also {names[meta.get('name')]})")
        names[meta.get("name")] = path
        if "resources-finalizer.argocd.argoproj.io" not in (meta.get("finalizers") or []):
            err("guards", path, "missing finalizer resources-finalizer.argocd.argoproj.io")
        if (meta.get("annotations") or {}).get("argocd.argoproj.io/sync-options") != "Prune=false,Delete=false":
            err("guards", path, "annotation argocd.argoproj.io/sync-options must be Prune=false,Delete=false")
        unit_dir = os.path.dirname(path)
        for s in spec.get("sources") or [spec.get("source") or {}]:
            if s.get("repoURL") == HOMELAB:
                if "path" in s and not (s["path"] + "/").startswith(unit_dir + "/"):
                    err("scope", path, f"source path {s['path']} is outside {unit_dir}")
                for vf in (s.get("helm") or {}).get("valueFiles", []):
                    if vf.startswith("$values/") and not vf[len("$values/"):].startswith(unit_dir + "/"):
                        err("scope", path, f"valueFile {vf} is outside {unit_dir}")
            elif s.get("repoURL") and not VERSION.match(str(s.get("targetRevision", ""))):
                err("revision", path, f"{s['repoURL']} targetRevision {s.get('targetRevision')!r} is not a release version")

# --- root include ---
root = yaml.safe_load(open("k8s/clusters/prod/root.yaml"))
inc = root["spec"]["source"].get("directory", {}).get("include")
if inc != ROOT_INCLUDE:
    err("root", "k8s/clusters/prod/root.yaml", f"include must be {ROOT_INCLUDE!r} (got {inc!r}); update hack/k3d/src/k3d_ci/repository.py + this lint together")

# --- manifests only in manifests*/ ---
for unit_dir in sorted({os.path.dirname(p) for p in names.values()}):
    if os.path.isfile(os.path.join(unit_dir, "Chart.yaml")):
        continue  # local Helm chart
    for f in sorted(os.listdir(unit_dir)):
        p = os.path.join(unit_dir, f)
        if os.path.isdir(p):
            if not re.match(r"^manifests(-[a-z0-9-]+)?$", f):
                err("manifests", p, "subdirectories must be manifests/ or manifests-<x>/")
        elif not (f in ROOT_OK or re.match(r"^(application|values)-[a-z0-9-]+\.yaml$", f) or f.endswith(".md")
                  or f in {".gitignore"} or (f.endswith(".json") and not f.endswith(".yaml"))):
            err("manifests", p, "raw manifests belong in manifests*/")

# --- values pins: F3 comment digest == sha: value ---
for path in sorted(glob.glob("k8s/*/*/*/values*.yaml")):
    for m in re.finditer(r"# renovate: depName=\S+ tag=\S+ digest=sha256:([a-f0-9]{64})[ \t]*\n[ \t]+sha:\s+\"([a-f0-9]{64})\"", open(path).read()):
        if m.group(1) != m.group(2):
            err("pins", path, "F3 comment digest and sha: value differ")

for i, a in enumerate(allow):
    if i not in used:
        errors.append(f"hack/lint/allowlist.yaml: stale entry {a['rule']} {a['file']} — remove it")

print(f"conventions: {len(names)} Applications checked, {len(errors)} problem(s)")
for e in errors:
    print("::error::" + e if os.environ.get("GITHUB_ACTIONS") else "  " + e)
sys.exit(1 if errors else 0)
