# pyright: basic
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from homelab_bootstrap import prereqs
from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.guided import Guide
from homelab_bootstrap.proc import Result, Runner


@dataclass
class Machine(Runner):
    """A runner whose PATH is a set of tool names; installing adds what the command provides."""

    present: set[str] = field(default_factory=set)
    installs: list[tuple[str, ...]] = field(default_factory=list)
    exit_code: int = 0

    def which(self, tool: str) -> str | None:
        return f"/bin/{tool}" if tool in self.present else None

    def run_attached(self, tool: str, *args: str) -> Result:
        self.installs.append((tool, *args))
        if self.exit_code == 0:
            self.present |= set(prereqs.SYSTEM_TOOLS)
        return Result(self.exit_code, "", "")


def machine(*present: str, **kwargs) -> Machine:
    return Machine({}, present=set(present), **kwargs)


ALL = set(prereqs.REQUIRED_TOOLS)
NO_GPG = ALL - {"gpg"}


def test_nothing_missing_asks_nothing() -> None:
    m = machine(*ALL)
    prereqs.ensure(m, Guide(interactive=False, ask=lambda _: pytest.fail("asked")))
    assert not m.installs


def test_macos_uses_brew_without_sudo() -> None:
    plan = prereqs.install_plan(
        machine("brew"), ["gpg", "ssh", "ssh-agent", "openssl"], system="Darwin"
    )
    assert plan is not None
    assert plan.argv == ("brew", "install", "gnupg", "openssh", "openssl@3")


def test_linux_uses_apt_with_sudo_unless_root() -> None:
    m = machine("apt-get", "sudo")
    plan = prereqs.install_plan(m, ["gpg", "ssh"], system="Linux", is_root=lambda: False)
    assert plan is not None
    assert plan.argv == ("sudo", "apt-get", "install", "-y", "gnupg", "openssh-client")
    root = prereqs.install_plan(m, ["gpg"], system="Linux", is_root=lambda: True)
    assert root is not None
    assert root.argv == ("apt-get", "install", "-y", "gnupg")


@pytest.mark.parametrize(
    ("system", "present"),
    [("Darwin", set()), ("Linux", set()), ("Linux", {"apt-get"}), ("Windows", {"brew"})],
)
def test_no_plan_when_the_package_manager_is_unavailable(system: str, present: set[str]) -> None:
    assert (
        prereqs.install_plan(machine(*present), ["gpg"], system=system, is_root=lambda: False)
        is None
    )


def test_install_runs_only_after_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prereqs.platform, "system", lambda: "Darwin")
    m = machine(*NO_GPG, "brew")
    prereqs.ensure(m, Guide(interactive=True, ask=lambda _: "y"))
    assert m.installs == [("brew", "install", "gnupg")]
    assert m.mutating_calls() == []  # operator-machine prerequisite, not a lab change


@pytest.mark.parametrize("answer", ["n", "", "maybe"])
def test_declined_install_runs_nothing_and_fails(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr(prereqs.platform, "system", lambda: "Darwin")
    m = machine(*NO_GPG, "brew")
    with pytest.raises(ConfigurationError, match="missing tools: gpg"):
        prereqs.ensure(m, Guide(interactive=True, ask=lambda _: answer))
    assert not m.installs


def test_non_interactive_never_installs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prereqs.platform, "system", lambda: "Darwin")
    m = machine(*NO_GPG, "brew")
    with pytest.raises(ConfigurationError, match="gpg"):
        prereqs.ensure(m, Guide(interactive=False))
    assert not m.installs


def test_failed_install_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prereqs.platform, "system", lambda: "Darwin")
    m = machine(*NO_GPG, "brew", exit_code=1)
    with pytest.raises(ConfigurationError, match=r"brew install gnupg failed \(exit 1\)"):
        prereqs.ensure(m, Guide(interactive=True, ask=lambda _: "y"))


def test_mise_tools_are_never_installed_by_us_but_explained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(prereqs.platform, "system", lambda: "Darwin")
    m = machine(*(ALL - {"rclone"}), "brew")
    with pytest.raises(ConfigurationError) as error:
        prereqs.ensure(m, Guide(interactive=True, ask=lambda _: pytest.fail("asked")))
    assert "rclone" in str(error.value)
    assert "mise install" in str(error.value)
    assert "mise activate" in str(error.value)
    assert not m.installs
