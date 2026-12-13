"""Every source repository of every Application must be allowed by the AppProject `homelab`.

The k3d replica rewrites the project to `sourceRepos: ["*"]`, so a chart repository missing from k8s/clusters/prod/project.yaml
passes every PR check and only fails in production ("application repo ... is not permitted in project 'homelab'").
"""

from __future__ import annotations

from pathlib import Path

import yaml

K8S = Path(__file__).resolve().parents[3] / "k8s"


def sources(application: dict) -> list[str]:
    spec = application["spec"]
    return [s["repoURL"] for s in ([spec["source"]] if "source" in spec else spec.get("sources", []))]


def test_every_application_source_is_in_the_project_source_repos() -> None:
    allowed = set(yaml.safe_load((K8S / "clusters/prod/project.yaml").read_text())["spec"]["sourceRepos"])
    missing = {}
    for path in sorted(K8S.glob("*/*/*/application*.yaml")):
        for repo in sources(yaml.safe_load(path.read_text())):
            if repo not in allowed:
                missing.setdefault(repo, []).append(str(path.relative_to(K8S)))
    assert not missing, f"add to spec.sourceRepos of k8s/clusters/prod/project.yaml: {missing}"
