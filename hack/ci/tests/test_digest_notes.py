# pyright: basic
"""What a Renovate image bump changes: the labels of the old and the new digest, as a table for the pull request."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import digest_notes as dn
from gitcli import Git

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64

VALUES = """\
radarr:
  image:
    repository: ghcr.io/linuxserver/radarr
    # renovate: depName=ghcr.io/linuxserver/radarr
    tag: "version-7.0.3.10918@{digest}"
"""
MANIFEST = "      containers:\n        - image: docker.io/library/nginx:1.30@{digest}\n"


def build(
    version: str, created: str = "2026-12-06T23:04:57Z", revision: str = "", source: str = ""
) -> dn.Build:
    return dn.Build(version, created, revision, source)


def test_values_and_manifest_pins_are_read_in_file_order() -> None:
    found = dn.pins(VALUES.format(digest=OLD) + MANIFEST.format(digest=NEW))
    assert found == [
        dn.Pin("ghcr.io/linuxserver/radarr", "version-7.0.3.10918", OLD),
        dn.Pin("docker.io/library/nginx", "1.30", NEW),
    ]


def test_a_digest_only_bump_shows_the_version_inside_the_image() -> None:
    before = dn.pins(VALUES.format(digest=OLD))
    after = dn.pins(VALUES.format(digest=NEW))

    def inspect(image, digest):
        return (
            build("7.0.3.10918-ls330")
            if digest == OLD
            else build("7.0.3.10918-ls331", "2026-12-14T06:54:35Z")
        )

    (row,) = [dn.describe(o, n, inspect) for o, n in dn.changed(before, after)]
    assert (
        "7.0.3.10918-ls330 → 7.0.3.10918-ls331" in row
        and "rebuilt, new build" in row
        and "2026-12-06 → 2026-12-14" in row
    )


def test_the_same_version_rebuilt_is_called_that_and_links_the_source_diff() -> None:
    def inspect(image, digest):
        return build(
            "17.12",
            revision="257c0b9b77a1" if digest == OLD else "a7ae2eb3e1be",
            source="https://github.com/cloudnative-pg/postgres-containers",
        )

    row = dn.describe(
        dn.Pin("ghcr.io/cloudnative-pg/postgresql", "17-standard-trixie", OLD),
        dn.Pin("ghcr.io/cloudnative-pg/postgresql", "17-standard-trixie", NEW),
        inspect,
    )
    assert "rebuilt, same version" in row and "/compare/257c0b9b77a1...a7ae2eb3e1be" in row


def test_a_tag_bump_is_a_new_version_and_an_unreadable_registry_says_so() -> None:
    old, new = dn.Pin("ghcr.io/x/y", "1.0.0", OLD), dn.Pin("ghcr.io/x/y", "1.1.0", NEW)
    assert "`1.0.0` → `1.1.0`" in dn.describe(
        old, new, lambda image, digest: build("1.0.0" if digest == OLD else "1.1.0")
    )
    assert "registry could not be read" in dn.describe(old, new, lambda image, digest: None)


def test_registry_text_cannot_inject_markdown_or_break_the_table() -> None:
    evil = build("1.0|[x](http://evil)`<script>\n## hi " + "z" * 300)
    row = dn.describe(
        dn.Pin("ghcr.io/x/y", "1", OLD), dn.Pin("ghcr.io/x/y", "1", NEW), lambda image, digest: evil
    )
    assert row.count("|") == 6, "five columns, whatever the registry says"
    assert "[" not in row and "]" not in row and "<" not in row and "\n" not in row
    assert len(row) < 700


def test_image_and_digest_names_are_validated_before_they_reach_the_registry_tool() -> None:
    assert dn.registry_build("ghcr.io/x/y; rm -rf /", OLD) is None
    assert dn.registry_build("ghcr.io/x/y", "sha256:nothex") is None


def test_nothing_is_rendered_when_no_pin_changed() -> None:
    assert dn.render([]) == ""
    assert dn.changed(dn.pins(VALUES.format(digest=OLD)), dn.pins(VALUES.format(digest=OLD))) == []


def test_a_new_or_removed_image_is_listed_without_inspecting_it() -> None:
    (row,) = [
        dn.describe(o, n, lambda *_: pytest.fail("not inspected"))
        for o, n in dn.changed([], dn.pins(MANIFEST.format(digest=NEW)))
    ]
    assert "added" in row


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_end_to_end_over_two_commits_and_untouched_files_are_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    values = tmp_path / "k8s/apps/media/media-stack/values.yaml"
    values.parent.mkdir(parents=True)
    values.write_text(VALUES.format(digest=OLD))
    (tmp_path / "k8s/apps/media/media-stack/other.yaml").write_text("a: 1\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    values.write_text(VALUES.format(digest=NEW))
    git(tmp_path, "commit", "-aqm", "bump")
    head = git(tmp_path, "rev-parse", "HEAD")
    out = dn.notes(
        Git(tmp_path),
        base,
        head,
        lambda image, digest: build("7.0.3.10918-ls330" if digest == OLD else "7.0.3.10918-ls331"),
    )
    assert (
        out.startswith(dn.MARKER)
        and out.count("| `ghcr.io/linuxserver/radarr`") == 1
        and "ls330 → 7.0.3.10918-ls331" in out
    )
    assert dn.main({"BASE": "nope", "HEAD": head}) == 1
    assert dn.main({"BASE": head, "HEAD": head, "PINS_ROOT": str(tmp_path)}, lambda *_: None) == 0
    assert capsys.readouterr().out == ""


def test_underscores_in_versions_survive_and_main_moving_on_is_not_part_of_the_change(
    tmp_path: Path,
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    path = tmp_path / "k8s/apps/a/b/values.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(VALUES.format(digest=OLD))
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    fork = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-q", "-b", "renovate/x")
    path.write_text(VALUES.format(digest=NEW))
    git(tmp_path, "commit", "-aqm", "bump")
    head = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-q", "main")
    other = tmp_path / "k8s/apps/a/b/other.yaml"
    other.write_text(
        MANIFEST.format(digest=NEW)
    )  # main gained a pin the pull request does not have
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "main moved on")
    tip = git(tmp_path, "rev-parse", "HEAD")
    assert fork != tip
    out = dn.notes(
        Git(tmp_path),
        tip,
        head,
        lambda image, digest: build(
            "5.3.1_v2.1.3-ls493" if digest == OLD else "5.3.1_v2.1.3-ls494"
        ),
    )
    assert (
        "5.3.1_v2.1.3-ls493 → 5.3.1_v2.1.3-ls494" in out
        and "nginx" not in out
        and "removed" not in out
    )
