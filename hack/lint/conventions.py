#!/usr/bin/env python3
"""Enforce k8s/CONVENTIONS.md (one directory per app). Run: python3 -I hack/lint/conventions.py

Structural rules (each failure names the file and the rule):
  layout    every application*.yaml sits at k8s/<apps|infra>/<category>/<unit>/, and no other
            file anywhere under k8s/ is an Argo CD Application (except clusters/prod/root.yaml)
  name      metadata.name == <unit> (application.yaml) or <unit>-<x> (application-<x>.yaml); unique
  root      root.yaml's include glob is exactly ROOT_INCLUDE (mirrored by
            hack/k3d/src/k3d_ci/repository.py)
  guards    finalizer resources-finalizer.argocd.argoproj.io + sync-options Prune=false,Delete=false
  scope     HomeLab paths (HomeLab source paths, any source's $values/… valueFiles) stay inside
            the unit directory
  manifests raw manifests live in manifests*/ (unit root holds only application*/values*/docs,
            or a local Helm chart)
  revision  external sources pin a release version, never a branch/HEAD
  pins      F3 (`sha:`) pins: comment digest == sha value
Exceptions: hack/lint/allowlist.yaml (rule + file + reason; stale entries fail too).

Needs Python >= 3.11 and PyYAML. Kept to one file on purpose: `python3 -I` can't import
sibling modules.
"""

from __future__ import annotations

import glob
import os
import string
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise
from typing import Any

import yaml

try:  # libyaml parses ~10x faster; PyPI's PyYAML wheels include it
    from yaml import CSafeLoader as SafeLoader
except ImportError:
    from yaml import SafeLoader

YamlMap = dict[str, Any]

REPO_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
ALLOWLIST = "hack/lint/allowlist.yaml"
ROOT_APP = "k8s/clusters/prod/root.yaml"
ROOT_INCLUDE = "{clusters/prod/project.yaml,apps/*/*/application*.yaml,infra/*/*/application*.yaml}"
K8S_YAML_FILES = "k8s/**/*.y*ml"
UNIT_VALUES_FILES = "k8s/*/*/*/values*.yaml"
HELM_TEMPLATES_DIR = "/templates/"

HOMELAB_REPO = "https://github.com/House-Operator/HomeLab.git"
VALUES_REF = "$values/"
FINALIZER = "resources-finalizer.argocd.argoproj.io"
SYNC_OPTIONS_ANNOTATION = "argocd.argoproj.io/sync-options"
SAFE_SYNC_OPTIONS = "Prune=false,Delete=false"

TIERS = ("apps", "infra")
UNIT_ROOT_FILES = frozenset(
    {"application.yaml", "values.yaml", ".helmignore", ".gitignore"}
)
UNIT_ROOT_SUFFIXES = (".md", ".json")

PIN_COMMENT = "# renovate: depName="
PIN_TAG = "tag="
PIN_DIGEST = "digest=sha256:"
PIN_SHA_KEY = "sha:"

SHA256_HEX_LENGTH = 64
DIGITS = frozenset(string.digits)
HEX_DIGITS = frozenset("0123456789abcdef")
SLUG_CHARS = frozenset(string.ascii_lowercase + string.digits + "-")
VERSION_SUFFIX_CHARS = frozenset(string.ascii_letters + string.digits + ".-")


class Rule(StrEnum):
    """Rule ids, as printed in reports and matched by allowlist entries."""

    LAYOUT = "layout"
    NAME = "name"
    ROOT = "root"
    GUARDS = "guards"
    SCOPE = "scope"
    MANIFESTS = "manifests"
    REVISION = "revision"
    PINS = "pins"


# --- Text matching ---


def consists_of(text: str, alphabet: frozenset[str]) -> bool:
    """True if text is non-empty and uses only characters from alphabet."""
    return text != "" and set(text) <= alphabet


def is_slug(text: str) -> bool:
    return consists_of(text, SLUG_CHARS)


def is_word(text: str) -> bool:
    """True if text is non-empty and has no whitespace."""
    return text != "" and not any(char.isspace() for char in text)


def is_sha256(text: str) -> bool:
    return len(text) == SHA256_HEX_LENGTH and consists_of(text, HEX_DIGITS)


def is_release_version(text: str) -> bool:
    """[v]MAJOR.MINOR.PATCH, optionally with a -prerelease or +build suffix."""
    version = text.removeprefix("v")
    end = next((i for i, char in enumerate(version) if char in "-+"), len(version))
    major_minor_patch = version[:end].split(".")
    suffix = version[end + 1 :]
    return (
        len(major_minor_patch) == 3
        and all(consists_of(number, DIGITS) for number in major_minor_patch)
        and (end == len(version) or consists_of(suffix, VERSION_SUFFIX_CHARS))
    )


def is_within(path: str, directory: str) -> bool:
    return (path + "/").startswith(directory + "/")


def after(text: str, prefix: str) -> str | None:
    """text without prefix, or None if text doesn't start with prefix."""
    return text[len(prefix) :] if text.startswith(prefix) else None


@dataclass(frozen=True)
class SlugPattern:
    """Names shaped <prefix><slug><suffix>, where <slug> is [a-z0-9-]+."""

    prefix: str
    suffix: str = ""

    def slug(self, name: str) -> str | None:
        """The <slug> part of name, or None if name doesn't have this shape."""
        if not (name.startswith(self.prefix) and name.endswith(self.suffix)):
            return None
        slug = name[len(self.prefix) : len(name) - len(self.suffix)]
        return slug if is_slug(slug) else None

    def matches(self, name: str) -> bool:
        return self.slug(name) is not None


APP_MEMBER_FILE = SlugPattern("application-", ".yaml")
VALUES_MEMBER_FILE = SlugPattern("values-", ".yaml")
MANIFESTS_MEMBER_DIR = SlugPattern("manifests-")


def is_manifests_dir(name: str) -> bool:
    return name == "manifests" or MANIFESTS_MEMBER_DIR.matches(name)


def is_unit_root_file(name: str) -> bool:
    return (
        name in UNIT_ROOT_FILES
        or name.endswith(UNIT_ROOT_SUFFIXES)
        or APP_MEMBER_FILE.matches(name)
        or VALUES_MEMBER_FILE.matches(name)
    )


# --- Files ---


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as file:
        return file.read()


def load_yaml(path: str) -> Any:
    return yaml.load(read_text(path), Loader=SafeLoader)


def load_yaml_maps(path: str) -> list[YamlMap]:
    """The mapping documents of a YAML file; [] if it isn't valid YAML."""
    try:
        documents: list[Any] = list(yaml.load_all(read_text(path), Loader=SafeLoader))
    except yaml.YAMLError:
        return []  # e.g. a Helm template; the yaml/kubeconform CI jobs own syntax
    return [document for document in documents if isinstance(document, dict)]


def section(mapping: YamlMap, key: str) -> YamlMap:
    """mapping[key], or {} if it is missing or null."""
    return mapping.get(key) or {}


# --- Model ---


def is_application(manifest: YamlMap) -> bool:
    return manifest.get("kind") == "Application"


def has_application_filename(path: str) -> bool:
    filename = os.path.basename(path)
    return filename.startswith("application") and filename.endswith(".yaml")


@dataclass(frozen=True)
class AppLocation:
    """The unit (and member) an Application file belongs to.

    Valid paths: k8s/<tier>/<category>/<unit>/application[-<member>].yaml
    """

    unit: str
    member: str | None

    @classmethod
    def parse(cls, path: str) -> AppLocation | None:
        try:
            root, tier, category, unit, filename = path.split("/")
        except ValueError:  # not five path segments
            return None
        if root != "k8s" or tier not in TIERS or not (is_slug(category) and is_slug(unit)):
            return None
        if filename == "application.yaml":
            return cls(unit, member=None)
        member = APP_MEMBER_FILE.slug(filename)
        return None if member is None else cls(unit, member)

    @property
    def expected_name(self) -> str:
        return self.unit if self.member is None else f"{self.unit}-{self.member}"


@dataclass(frozen=True)
class Source:
    """One entry of an Application's spec.source / spec.sources."""

    spec: YamlMap

    @property
    def repo_url(self) -> str | None:
        return self.spec.get("repoURL")

    @property
    def is_homelab(self) -> bool:
        return self.repo_url == HOMELAB_REPO

    @property
    def is_external(self) -> bool:
        return bool(self.repo_url) and not self.is_homelab

    @property
    def path(self) -> str | None:
        return self.spec.get("path")

    @property
    def target_revision(self) -> str | None:
        return self.spec.get("targetRevision")

    @property
    def value_files(self) -> list[str]:
        return section(self.spec, "helm").get("valueFiles") or []


@dataclass(frozen=True)
class Application:
    """An Argo CD Application manifest at a valid location."""

    path: str
    location: AppLocation
    manifest: YamlMap

    @property
    def directory(self) -> str:
        return os.path.dirname(self.path)

    @property
    def name(self) -> str | None:
        return self._metadata.get("name")

    @property
    def finalizers(self) -> list[str]:
        return self._metadata.get("finalizers") or []

    @property
    def sync_options(self) -> str | None:
        return section(self._metadata, "annotations").get(SYNC_OPTIONS_ANNOTATION)

    @property
    def sources(self) -> list[Source]:
        spec = section(self.manifest, "spec")
        sources: list[YamlMap] = spec.get("sources") or [section(spec, "source")]
        return [Source(source) for source in sources]

    @property
    def _metadata(self) -> YamlMap:
        return section(self.manifest, "metadata")


@dataclass(frozen=True)
class Pin:
    """An F3 image pin in a values file, as Renovate's F3 manager writes it:

    # renovate: depName=<image> tag=<tag> digest=sha256:<hex>
      sha: "<hex>"
    """

    comment_digest: str
    sha: str

    @classmethod
    def find_all(cls, text: str) -> Iterator[Pin]:
        for comment_line, sha_line in pairwise(text.split("\n")):
            comment_digest = cls._parse_comment(comment_line)
            sha = cls._parse_sha(sha_line)
            if comment_digest is not None and sha is not None:
                yield cls(comment_digest, sha)

    @property
    def is_consistent(self) -> bool:
        return self.comment_digest == self.sha

    @staticmethod
    def _parse_comment(line: str) -> str | None:
        """<hex> from a line ending in the '# renovate: depName=…' comment."""
        _, marker, fields = line.rpartition(PIN_COMMENT)
        words = fields.rstrip(" \t").split(" ")
        if not marker or len(words) != 3 or not all(map(is_word, words)):
            return None
        _image, tag, digest = words
        sha = after(digest, PIN_DIGEST)
        if after(tag, PIN_TAG) and sha is not None and is_sha256(sha):
            return sha
        return None

    @staticmethod
    def _parse_sha(line: str) -> str | None:
        """<hex> from an indented 'sha: "<hex>"' line."""
        entry = line.lstrip(" \t")
        value = after(entry, PIN_SHA_KEY)
        if entry == line or value is None or not value[:1].isspace():
            return None  # needs indentation, and whitespace after the key
        quoted = after(value.lstrip(), '"')
        if quoted is None:
            return None
        sha, closing_quote, _ = quoted.partition('"')
        return sha if closing_quote and is_sha256(sha) else None


# --- Reporting ---


@dataclass(frozen=True)
class Violation:
    rule: Rule
    path: str
    message: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.rule, self.path)

    def __str__(self) -> str:
        return f"{self.path}: [{self.rule}] {self.message}"


@dataclass(frozen=True)
class AllowEntry:
    rule: str
    file: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.rule, self.file)


class Allowlist:
    """Accepted exceptions (hack/lint/allowlist.yaml); unneeded entries are stale."""

    def __init__(self, entries: list[AllowEntry]) -> None:
        self._entries = entries

    @classmethod
    def load(cls) -> Allowlist:
        raw: list[dict[str, str]] = load_yaml(ALLOWLIST) or []
        return cls([AllowEntry(entry["rule"], entry["file"]) for entry in raw])

    def problems(self, violations: list[Violation]) -> list[str]:
        """The violations no entry excuses, followed by the stale entries."""
        excused = {entry.key for entry in self._entries}
        unexcused = [str(v) for v in violations if v.key not in excused]
        return unexcused + self._stale_entries(violations)

    def _stale_entries(self, violations: list[Violation]) -> list[str]:
        """Entries that excuse no violation, or repeat an earlier entry."""
        found = {violation.key for violation in violations}
        seen: set[tuple[str, str]] = set()
        stale: list[str] = []
        for entry in self._entries:
            if entry.key not in found or entry.key in seen:
                stale.append(
                    f"{ALLOWLIST}: stale entry {entry.rule} {entry.file} — remove it"
                )
            seen.add(entry.key)
        return stale


# --- Rules ---


class ConventionsLinter:
    """Checks the repository (the current directory) against every rule.

    _check_* methods walk the tree and report; *_problems methods yield the messages
    of one rule for one object.
    """

    def __init__(self) -> None:
        self.applications: list[Application] = []
        self.violations: list[Violation] = []

    def run(self) -> list[Violation]:
        for path in sorted(glob.glob(K8S_YAML_FILES, recursive=True)):
            if path != ROOT_APP:
                self._check_yaml_file(path)
        self._check_root_include()
        self._check_unit_directories()
        self._check_pins()
        return self.violations

    def _report(self, rule: Rule, path: str, *messages: str) -> None:
        self.violations.extend(Violation(rule, path, message) for message in messages)

    def _check_yaml_file(self, path: str) -> None:
        """layout: only k8s/<tier>/<category>/<unit>/application[-<x>].yaml is an app."""
        documents = [] if HELM_TEMPLATES_DIR in path else load_yaml_maps(path)
        if not (has_application_filename(path) or any(map(is_application, documents))):
            return
        location = AppLocation.parse(path)
        if location is None:
            self._report(
                Rule.LAYOUT,
                path,
                "Applications must be k8s/<apps|infra>/<category>/<unit>/application[-<x>].yaml",
            )
        elif len(documents) != 1 or not is_application(documents[0]):
            self._report(
                Rule.LAYOUT, path, "must contain exactly one document, an Application"
            )
        else:
            self._check_application(Application(path, location, documents[0]))

    def _check_application(self, app: Application) -> None:
        self._report(Rule.NAME, app.path, *self._name_problems(app))
        self._report(Rule.GUARDS, app.path, *self._guard_problems(app))
        for source in app.sources:
            self._report(Rule.SCOPE, app.path, *self._scope_problems(app, source))
            if source.is_external:
                self._report(Rule.REVISION, app.path, *self._revision_problems(source))
        self.applications.append(app)

    def _name_problems(self, app: Application) -> Iterator[str]:
        """name: metadata.name follows the file's location and is unique."""
        expected = app.location.expected_name
        if app.name != expected:
            yield f"metadata.name {app.name!r} must be {expected!r}"
        same_name = [
            other.path for other in self.applications if other.name == app.name
        ]
        if same_name:
            yield f"duplicate Application name (also {same_name[-1]})"

    @staticmethod
    def _guard_problems(app: Application) -> Iterator[str]:
        """guards: the resources finalizer and Prune=false,Delete=false are set."""
        if FINALIZER not in app.finalizers:
            yield f"missing finalizer {FINALIZER}"
        if app.sync_options != SAFE_SYNC_OPTIONS:
            yield f"annotation {SYNC_OPTIONS_ANNOTATION} must be {SAFE_SYNC_OPTIONS}"

    @staticmethod
    def _scope_problems(app: Application, source: Source) -> Iterator[str]:
        """scope: HomeLab paths stay in the app's unit directory.

        $values/ is the HomeLab source with `ref: values`, so its valueFiles are checked
        on every source (they sit on the external chart's source).
        """
        homelab_path = source.path if source.is_homelab else None
        if homelab_path is not None and not is_within(homelab_path, app.directory):
            yield f"source path {homelab_path} is outside {app.directory}"
        for value_file in source.value_files:
            repo_path = after(value_file, VALUES_REF)
            if repo_path is not None and not is_within(repo_path, app.directory):
                yield f"valueFile {value_file} is outside {app.directory}"

    @staticmethod
    def _revision_problems(source: Source) -> Iterator[str]:
        """revision: an external source pins a release version."""
        revision = source.target_revision
        if not is_release_version(str(revision)):  # str(): YAML may give a number
            yield f"{source.repo_url} targetRevision {revision!r} is not a release version"

    def _check_root_include(self) -> None:
        """root: the root app includes exactly what hack/k3d/src/k3d_ci/repository.py lists."""
        source = section(section(load_yaml(ROOT_APP), "spec"), "source")
        include = section(source, "directory").get("include")
        if include != ROOT_INCLUDE:
            self._report(
                Rule.ROOT,
                ROOT_APP,
                f"include must be {ROOT_INCLUDE!r} (got {include!r}); "
                "update hack/k3d/src/k3d_ci/repository.py + this lint together",
            )

    def _check_unit_directories(self) -> None:
        """manifests: a unit's root holds only application/values files and docs."""
        for directory in sorted({app.directory for app in self.applications}):
            if os.path.isfile(os.path.join(directory, "Chart.yaml")):
                continue  # a local Helm chart has its own layout
            for name in sorted(os.listdir(directory)):
                path = os.path.join(directory, name)
                self._report(Rule.MANIFESTS, path, *self._unit_entry_problems(path))

    @staticmethod
    def _unit_entry_problems(path: str) -> Iterator[str]:
        name = os.path.basename(path)
        if os.path.isdir(path):
            if not is_manifests_dir(name):
                yield "subdirectories must be manifests/ or manifests-<x>/"
        elif not is_unit_root_file(name):
            yield "raw manifests belong in manifests*/"

    def _check_pins(self) -> None:
        """pins: each F3 pin's comment digest equals its sha: value."""
        for path in sorted(glob.glob(UNIT_VALUES_FILES)):
            for pin in Pin.find_all(read_text(path)):
                if not pin.is_consistent:
                    self._report(
                        Rule.PINS, path, "F3 comment digest and sha: value differ"
                    )


def main() -> int:
    os.chdir(REPO_ROOT)  # every path, including allowlist entries, is repo-relative
    linter = ConventionsLinter()
    problems = Allowlist.load().problems(linter.run())
    checked = len(linter.applications)
    print(f"conventions: {checked} Applications checked, {len(problems)} problem(s)")
    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") else "  "
    for problem in problems:
        print(prefix + problem)  # ::error:: lines become GitHub Actions annotations
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
