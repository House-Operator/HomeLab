# ruff: noqa: E501  (the pin patterns and the Markdown table rows are long on purpose)
"""Say what a Renovate image bump really changes.

An image pinned as `tag@sha256:...` gets a new digest whenever the publisher rebuilds the SAME tag
(security patches, a new base image). Renovate then shows two digests and nothing a person can judge.
This reads the pins of the files a pull request touches (before and after), asks the registry what each
digest is (the image's own labels: version, build time, source revision) and prints a table for a pull
request comment.

Inputs (environment): BASE and HEAD (commit ids of the pull request), optional PINS_ROOT (default:
current directory). Output: Markdown on stdout, EMPTY when no image pin changed. Registry text is
untrusted: it is cut to a line, stripped of control characters and Markdown, and never reaches a shell
(argv lists only).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from gitcli import Git, GitError, is_commit_id

MARKER = "<!-- digest-notes -->"
IMAGE = re.compile(r"[a-z0-9][a-z0-9._-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)+")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
# Helm values: `# renovate: depName=<image>` then `tag: "<tag>@sha256:..."` (format F1 of .github/renovate.json5)
VALUES_PIN = re.compile(
    r'# renovate: depName=(?P<image>\S+)[ \t]*\n[ \t]*tag:[ \t]*"(?P<tag>[^@"\s]+)@(?P<digest>sha256:[a-f0-9]{64})"'
)
# manifests: `image: <repo>:<tag>@sha256:...`
MANIFEST_PIN = re.compile(
    r'image:[ \t]*"?(?P<image>[a-z0-9][a-z0-9._:/-]*?):(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]*)@(?P<digest>sha256:[a-f0-9]{64})'
)
FIELD_LIMIT = 80
PIN_FILES = (".yaml", ".yml")


@dataclass(frozen=True)
class Pin:
    image: str
    tag: str
    digest: str


@dataclass(frozen=True)
class Build:
    version: str
    created: str
    revision: str
    source: str


Inspector = Callable[[str, str], Build | None]


def clean(text: object, limit: int = FIELD_LIMIT) -> str:
    """One short, printable, Markdown-inert line from untrusted text."""
    printable = "".join(
        ch if ch.isprintable() and ch not in "|`<>[]*\\" else " " for ch in str(text)
    )
    line = " ".join(printable.split())
    return line[:limit] + ("…" if len(line) > limit else "")


def pins(text: str) -> list[Pin]:
    """Every image pin of a file, in file order."""
    found: list[tuple[int, Pin]] = []
    for pattern in (VALUES_PIN, MANIFEST_PIN):
        for match in pattern.finditer(text):
            pin = Pin(match["image"], match["tag"], match["digest"])
            if (
                IMAGE.fullmatch(pin.image)
                and TAG.fullmatch(pin.tag)
                and DIGEST.fullmatch(pin.digest)
            ):
                found.append((match.start(), pin))
    return [pin for _, pin in sorted(found, key=lambda item: item[0])]


def changed(before: list[Pin], after: list[Pin]) -> list[tuple[Pin | None, Pin | None]]:
    """Pins that differ, matched per image in order (a bump keeps the image; added/removed ones pair with None)."""
    result: list[tuple[Pin | None, Pin | None]] = []
    images = dict.fromkeys([p.image for p in before] + [p.image for p in after])
    for image in images:
        old = [p for p in before if p.image == image]
        new = [p for p in after if p.image == image]
        for index in range(max(len(old), len(new))):
            first = old[index] if index < len(old) else None
            second = new[index] if index < len(new) else None
            if first != second:
                result.append((first, second))
    return result


def _mapping(value: object) -> dict[str, Any]:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def registry_build(image: str, digest: str) -> Build | None:
    """The image's own labels, read from the registry (linux/amd64: the architecture the cluster runs). None = could not be read."""
    if not (IMAGE.fullmatch(image) and DIGEST.fullmatch(digest)):
        return None
    try:
        done = subprocess.run(  # noqa: S603
            ["skopeo", "inspect", "--override-os", "linux", "--override-arch", "amd64", "--config", f"docker://{image}@{digest}"],  # noqa: S607
            capture_output=True, text=True, check=False, timeout=120,
        )  # fmt: skip
        config = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if not isinstance(config, dict):
        return None
    top = _mapping(cast("object", config))
    labels = _mapping(_mapping(top.get("config")).get("Labels"))
    return Build(
        version=str(
            labels.get("org.opencontainers.image.version") or labels.get("build_version") or ""
        ),
        created=str(top.get("created") or labels.get("org.opencontainers.image.created") or ""),
        revision=str(labels.get("org.opencontainers.image.revision") or ""),
        source=str(labels.get("org.opencontainers.image.source") or ""),
    )


def compare_link(old: Build, new: Build) -> str:
    source = old.source.removesuffix(".git").rstrip("/")
    if (
        source.startswith("https://github.com/")
        and re.fullmatch(r"[0-9a-f]{7,40}", old.revision)
        and re.fullmatch(r"[0-9a-f]{7,40}", new.revision)
    ):
        return f" [diff]({source}/compare/{old.revision}...{new.revision})"
    return ""


def describe(old: Pin | None, new: Pin | None, inspect: Inspector) -> str:
    """One table row."""
    shown = new or old
    if shown is None:
        raise ValueError("a pin change needs a before or an after")
    name = f"`{clean(shown.image)}`"
    if old is None or new is None:
        return f"| {name} | {'added' if new else 'removed'} | `{clean(shown.tag)}` | | |"
    before = inspect(old.image, old.digest)
    after = inspect(new.image, new.digest)
    tag = (
        f"`{clean(old.tag)}`" if old.tag == new.tag else f"`{clean(old.tag)}` → `{clean(new.tag)}`"
    )
    if before is None or after is None:
        return f"| {name} | {tag} | digest only: the registry could not be read | | |"
    versions = f"{clean(before.version) or '?'} → {clean(after.version) or '?'}"
    if old.tag == new.tag:
        kind = "rebuilt, same version" if before.version == after.version else "rebuilt, new build"
    else:
        kind = "new version"
    built = f"{clean(before.created)[:10]} → {clean(after.created)[:10]}"
    return f"| {name} | {tag} | **{versions}** ({kind}) | {built} |{compare_link(before, after)} |"


def render(rows: list[str]) -> str:
    if not rows:
        return ""
    header = "| Image | Tag | Version inside the image | Built | Changes |\n|---|---|---|---|---|"
    note = ("A digest bump keeps the tag but replaces the image: the publisher rebuilt it. The version column is what the image "
            "itself says (its labels), so a rebuild such as `ls330 → ls331` is visible here and not in the tag.")  # fmt: skip
    return (
        f"{MARKER}\n### What these image bumps change\n\n{header}\n"
        + "\n".join(rows)
        + f"\n\n{note}\n"
    )


def notes(git: Git, base: str, head: str, inspect: Inspector) -> str:
    base = git.out(
        "merge-base", base, head
    )  # a pull request branched from an older main must not show main's own changes
    files = git.names("diff", "--name-only", "-z", "--diff-filter=AM", f"{base}...{head}")
    rows: list[str] = []
    for path in files:
        if not path.startswith("k8s/") or not path.endswith(PIN_FILES):
            continue
        before = git.run("show", f"{base}:{path}", check=False)
        after = git.run("show", f"{head}:{path}", check=False)
        for old, new in changed(
            pins(before.stdout if before.returncode == 0 else ""),
            pins(after.stdout if after.returncode == 0 else ""),
        ):
            rows.append(describe(old, new, inspect))
    return render(rows)


def main(env: Mapping[str, str] | None = None, inspect: Inspector = registry_build) -> int:
    values = os.environ if env is None else env
    base, head = values.get("BASE", ""), values.get("HEAD", "")
    if not (is_commit_id(base) and is_commit_id(head)):
        sys.stderr.write("BASE and HEAD must be commit ids\n")
        return 1
    try:
        sys.stdout.write(notes(Git(Path(values.get("PINS_ROOT", "."))), base, head, inspect))
    except GitError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
