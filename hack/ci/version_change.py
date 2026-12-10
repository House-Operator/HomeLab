"""Did a push change the Talos or Kubernetes version? (decides whether cluster-upgrade has work)

Used by the `changed` job of .github/workflows/cluster-upgrade.yaml. The push is compared with the
commit the branch pointed at BEFORE it, not with HEAD^: merge-queue entries that land within seconds
arrive as ONE push of several commits, and HEAD^ only shows the last. Whenever the answer cannot be
established the decision is "upgrade": the upgrade tool compares with the live cluster and the
`homelab` environment asks for approval first, so a needless run costs a click, a missed one costs
a stale cluster.

Inputs (environment): EVENT_NAME, BEFORE (github.event.before), optional TFVARS and REMOTE.
Output: `upgrade=true|false` in $GITHUB_OUTPUT; the reason goes to the log.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from gitcli import NO_COMMIT, Git, GitError, is_commit_id

TFVARS = "tofu/clusters/prod/talos_cluster.auto.tfvars"


@dataclass(frozen=True)
class Decision:
    upgrade: bool
    reason: str


class VersionSource(Protocol):
    """Where versions come from: a repository at a revision (a fake in the tests)."""

    def fetch(self, revision: str) -> bool:
        """Make `revision` available locally; False if the remote does not have it."""
        raise NotImplementedError

    def read(self, revision: str, path: str) -> str | None:
        """The file's text at `revision`, or None if it does not exist there."""
        raise NotImplementedError


@dataclass(frozen=True)
class GitSource:
    git: Git
    remote: str = "origin"

    def fetch(self, revision: str) -> bool:
        return (
            self.git.run(
                "fetch", "--no-tags", "--depth=1", self.remote, revision, check=False
            ).returncode
            == 0
        )

    def read(self, revision: str, path: str) -> str | None:
        done = self.git.run("show", f"{revision}:{path}", check=False)
        return done.stdout if done.returncode == 0 else None


class VersionFile:
    """The `*_version` settings of the cluster tfvars that an upgrade has to act on."""

    KEYS = ("talos_version", "kubernetes_version")

    def __init__(self, text: str) -> None:
        self.versions = self._parse(text)

    @classmethod
    def _parse(cls, text: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for line in text.splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() in cls.KEYS:
                parsed = cls._quoted(value)
                if parsed is not None:
                    found[key.strip()] = parsed
        return found

    @staticmethod
    def _quoted(value: str) -> str | None:
        """The text of a leading "quoted string"; None if the value is not one (a comment line)."""
        value = value.strip()
        if not value.startswith('"'):
            return None
        end = value.find('"', 1)
        return value[1:end] if end > 0 else None

    def complete(self) -> bool:
        return set(self.versions) == set(self.KEYS)


class ChangeDetector:
    def __init__(self, source: VersionSource, path: str = TFVARS) -> None:
        self.source = source
        self.path = path

    def decide(self, event: str, before: str, head: str = "HEAD") -> Decision:
        if event != "push":
            return Decision(
                True, f"{event or 'manual'} run: the tool compares with the live cluster"
            )
        if not is_commit_id(before) or before == NO_COMMIT:
            return Decision(True, "no previous commit to compare with (new branch?)")
        if not self.source.fetch(before):
            return Decision(True, f"previous commit {before[:8]} cannot be fetched")
        old, new = self._versions(before), self._versions(head)
        if old is None or new is None:
            return Decision(True, f"{self.path} is missing or has no versions: cannot compare")
        if old.versions == new.versions:
            return Decision(False, f"no version change between {before[:8]} and {head}")
        changed = ", ".join(
            f"{key} {old.versions.get(key, '-')} -> {new.versions.get(key, '-')}"
            for key in VersionFile.KEYS
            if old.versions.get(key) != new.versions.get(key)
        )
        return Decision(True, f"version change: {changed}")

    def _versions(self, revision: str) -> VersionFile | None:
        text = self.source.read(revision, self.path)
        parsed = VersionFile(text) if text is not None else None
        return parsed if parsed is not None and parsed.complete() else None


def write_output(decision: Decision) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(f"upgrade={'true' if decision.upgrade else 'false'}\n")
    verdict = "needed" if decision.upgrade else "not needed"
    print(f"::notice::cluster-upgrade {verdict}: {decision.reason}")  # noqa: T201


def main() -> int:
    try:
        source = GitSource(Git(Path.cwd(), {}), os.environ.get("REMOTE", "origin"))
        decision = ChangeDetector(source, os.environ.get("TFVARS", TFVARS)).decide(
            os.environ.get("EVENT_NAME", ""), os.environ.get("BEFORE", "")
        )
    except (GitError, OSError) as error:
        decision = Decision(True, f"could not compare ({error})")
        print(f"::warning::{decision.reason}")  # noqa: T201
    write_output(decision)
    return 0


if __name__ == "__main__":
    sys.exit(main())
