"""The Argo CD Applications that `root` syncs, read from a HomeLab checkout.

`app_files()` mirrors root's include glob in k8s/clusters/prod/root.yaml,
`{clusters/prod/project.yaml,apps/*/*/application*.yaml,infra/*/*/application*.yaml}`: one
unit per k8s/<apps|infra>/<category>/<unit>/ holding application.yaml plus optional
application-<x>.yaml family members. hack/lint/conventions.py fails a PR whose tree would
make this list and root's glob disagree.
"""

from __future__ import annotations

from pathlib import Path

from k3d_ci.argocd import APPLICATION_KIND, SKIP, Application
from k3d_ci.console import log
from k3d_ci.yamlio import YAMLError, is_kind, load_documents

APPLICATION_TIERS = ("apps", "infra")
APP_FILE_PATTERN = "*/*/application*.yaml"


class HomelabRepository:
    def __init__(self, root: Path) -> None:
        self.root = root

    def app_files(self) -> list[Path]:
        """Every k8s/<tier>/<category>/<unit>/application*.yaml (regular files), sorted."""
        files = [
            path
            for tier in APPLICATION_TIERS
            for path in (self.root / "k8s" / tier).glob(APP_FILE_PATTERN)
            if path.is_file() and not path.is_symlink()
        ]
        return sorted(files, key=self.relative)

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def applications(self) -> list[Application]:
        """Every Application document across the app files (multi-document aware)."""
        found: list[Application] = []
        for path in self.app_files():
            try:
                documents = load_documents(path)
            except YAMLError as error:
                log.warning("skipping unparsable %s: %s", self.relative(path), error)
                continue
            found += [
                application
                for document in documents
                if is_kind(document, APPLICATION_KIND)
                and (application := Application.parse(document)) is not None
            ]
        return found

    def expected_application_names(self) -> list[str]:
        """Names of the Applications root should create: all of them minus `expect: skip`."""
        return [
            application.name
            for application in self.applications()
            if application.name and application.expectation != SKIP
        ]

    def chart_version(self, app_file: Path, chart: str) -> str | None:
        """targetRevision of the first source in `app_file` that installs Helm chart `chart`."""
        for document in load_documents(app_file):
            application = Application.parse(document)
            for source in application.sources if application else ():
                if source.chart == chart:
                    return source.target_revision or None
        return None
