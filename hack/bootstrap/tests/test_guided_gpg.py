# pyright: basic
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import FakeRunner
from homelab_bootstrap import gpg
from homelab_bootstrap.errors import ConfigurationError, GuidedStepError
from homelab_bootstrap.guided import Guide
from homelab_bootstrap.proc import Result


def make_guide(answers: list[str], *, interactive: bool = True, plan: bool = False) -> Guide:
    queue = list(answers)
    return Guide(interactive=interactive, plan_only=plan, ask=lambda _p: queue.pop(0))


def test_satisfied_step_asks_for_nothing() -> None:
    guide = make_guide([])
    assert guide.step("t", "why", ["cmd"], lambda: True) is False


def test_step_waits_for_done_then_rechecks() -> None:
    state = {"ok": False}
    answers = ["nope", "done"]

    def ask(_prompt: str) -> str:
        reply = answers.pop(0)
        if reply == "done":
            state["ok"] = True
        return reply

    guide = Guide(interactive=True, ask=ask)
    assert guide.step("t", "why", ["cmd"], lambda: state["ok"]) is True


def test_done_without_effect_is_not_accepted() -> None:
    guide = make_guide(["done", "done", "done"])
    with pytest.raises(GuidedStepError, match="still not satisfied"):
        guide.step("t", "why", ["cmd"], lambda: False)


def test_abort_and_noninteractive_and_plan() -> None:
    with pytest.raises(GuidedStepError, match="aborted"):
        make_guide(["abort"]).step("t", "why", ["cmd"], lambda: False)
    with pytest.raises(GuidedStepError, match="not interactive"):
        make_guide([], interactive=False).step("t", "why", ["cmd"], lambda: False)
    assert (
        make_guide([], interactive=False, plan=True).step("t", "why", ["cmd"], lambda: False)
        is True
    )


def test_confirm_defaults_to_no_when_not_interactive() -> None:
    assert make_guide([], interactive=False).confirm("sure?") is False
    assert make_guide(["y"]).confirm("sure?") is True
    assert make_guide(["maybe"]).confirm("sure?") is False


def test_guided_commands_show_addresses_but_not_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    from homelab_bootstrap.redact import REDACTOR

    REDACTOR.register("the-secret-value")
    make_guide([], interactive=False, plan=True).step(
        "t", "why", ["ssh root@10.10.6.5 the-secret-value"], lambda: False
    )
    out = capsys.readouterr().out
    assert "10.10.6.5" in out
    assert "the-secret-value" not in out


def test_gpg_passphrase_goes_through_an_fd_only(tmp_path: Path) -> None:
    encrypted = tmp_path / "in.gpg"
    encrypted.write_bytes(b"x")
    captured: list[tuple[tuple[str, ...], dict[str, bytes]]] = []

    def handler(tool: str, args, stdin, env) -> Result:
        captured.append((tuple(args), {}))
        return Result(0, "plaintext: yes\n", "")

    runner = FakeRunner(environ={}, handler=handler)
    assert gpg.decrypt(runner, encrypted, "pass-phrase-123") == "plaintext: yes\n"
    assert "pass-phrase-123" not in " ".join(captured[0][0])
    assert "{fd:pass}" in captured[0][0]
    assert runner.seen_fds[0] == {"pass": b"pass-phrase-123"}


def test_gpg_failures_do_not_reveal_anything(tmp_path: Path) -> None:
    encrypted = tmp_path / "in.gpg"
    encrypted.write_bytes(b"x")
    runner = FakeRunner(environ={}, handler=lambda *_: Result(2, "", "gpg: decryption failed"))
    with pytest.raises(ConfigurationError, match="could not decrypt"):
        gpg.decrypt(runner, encrypted, "pass-phrase-123")
    with pytest.raises(ConfigurationError, match="not found"):
        gpg.decrypt(runner, tmp_path / "missing.gpg", "pass-phrase-123")


def test_gpg_encrypt_refuses_to_overwrite_and_never_writes_plaintext(tmp_path: Path) -> None:
    out = tmp_path / "out.gpg"
    runner = FakeRunner(
        environ={}, handler=lambda *_: (out.write_bytes(b"cipher"), Result(0, "", ""))[1]
    )
    gpg.encrypt(runner, "secret: yes\n", out, "pass-phrase-123")
    assert out.stat().st_mode & 0o777 == 0o600
    assert runner.seen_stdin[0] == "secret: yes\n"
    with pytest.raises(ConfigurationError, match="overwrite"):
        gpg.encrypt(runner, "x", out, "pass-phrase-123")
    assert [p.name for p in tmp_path.iterdir()] == ["out.gpg"]
