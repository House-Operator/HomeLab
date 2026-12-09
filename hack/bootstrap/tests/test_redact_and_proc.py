# pyright: basic
from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from homelab_bootstrap import console
from homelab_bootstrap.errors import CommandError
from homelab_bootstrap.proc import Runner
from homelab_bootstrap.redact import MASK, REDACTOR, mask_registered, scrub


def test_scrub_masks_secrets_ips_and_macs() -> None:
    REDACTOR.register("hunter2-secret")
    text = scrub("pw=hunter2-secret host 10.10.4.14 mac EC:71:DB:83:00:13")
    assert "hunter2-secret" not in text
    assert MASK in text
    assert "10.10.4.14" not in text
    assert "EC:71" not in text


def test_mask_registered_keeps_addresses() -> None:
    REDACTOR.register("hunter2-secret")
    assert mask_registered("ssh 10.10.6.5 hunter2-secret") == f"ssh 10.10.6.5 {MASK}"


def test_multiline_secret_is_masked_line_by_line() -> None:
    REDACTOR.register("-----BEGIN KEY-----\nAAAABBBBCCCC\n-----END KEY-----")
    assert "AAAABBBBCCCC" not in scrub("fragment AAAABBBBCCCC appeared")


def test_logging_passes_through_the_redactor(capsys: pytest.CaptureFixture[str]) -> None:
    console.configure_logging(verbose=False)
    REDACTOR.register("topsecretvalue")
    console.log.info("value=%s ip=%s", "topsecretvalue", "192.168.1.9")
    out = capsys.readouterr().out
    assert "topsecretvalue" not in out
    assert "192.168.1.9" not in out
    logging.getLogger("homelab_bootstrap").handlers.clear()


@pytest.fixture
def runner() -> Runner:
    import os

    return Runner({"PATH": os.environ["PATH"]})


def test_fd_secret_is_inherited_not_in_argv(runner: Runner) -> None:
    result = runner.run("cat", "/dev/fd/{fd:pw}", fds={"pw": b"s3cr3t-value"})
    assert result.stdout == "s3cr3t-value"
    recorded = runner.calls[-1]
    assert "s3cr3t-value" not in " ".join(recorded.args)


def test_stdin_input_and_env_are_per_call(runner: Runner) -> None:
    result = runner.run(
        "sh", "-c", 'printf "%s|%s" "$SECRET" "$(cat)"', env={"SECRET": "e"}, input_text="in"
    )
    assert result.stdout == "e|in"
    assert "SECRET" not in runner.environ


def test_withheld_env_is_removed() -> None:
    import os

    r = Runner(
        {"PATH": os.environ["PATH"], "AWS_SECRET_ACCESS_KEY": "x"},
        withheld=["aws_secret_access_key"],
    )
    assert "AWS_SECRET_ACCESS_KEY" not in r.environ


def test_failure_message_is_scrubbed_and_tail_only(runner: Runner) -> None:
    REDACTOR.register("leaky-credential")
    with pytest.raises(CommandError) as caught:
        runner.run("sh", "-c", "echo leaky-credential >&2; echo 10.1.2.3 >&2; exit 3")
    message = str(caught.value)
    assert "leaky-credential" not in message
    assert "10.1.2.3" not in message
    assert "exit 3" in message


def test_plan_mode_skips_mutating_commands(tmp_path: Path) -> None:
    import os

    marker = tmp_path / "touched"
    r = Runner({"PATH": os.environ["PATH"]}, plan_only=True)
    r.run("touch", str(marker), mutating=True)
    assert not marker.exists()
    r.run("touch", str(marker), mutating=False)
    assert marker.exists()
    assert len(r.mutating_calls()) == 1


def test_missing_tool_is_a_clean_error(runner: Runner) -> None:
    with pytest.raises(CommandError, match="not found"):
        runner.run("definitely-not-a-real-tool-xyz")


def test_timeout(runner: Runner) -> None:
    with pytest.raises(CommandError, match="timed out"):
        runner.run(sys.executable, "-c", "import time; time.sleep(5)", timeout=0.2)
