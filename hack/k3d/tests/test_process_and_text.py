from __future__ import annotations

import os
import sys

import pytest

from k3d_ci.errors import CommandError
from k3d_ci.process import CommandRunner
from k3d_ci.textscan import mentions_kind, sets_field


def test_secret_variables_never_reach_child_processes() -> None:
    environ = {**os.environ, "GITHUB_TOKEN": "token-value-1234", "SAFE_VALUE": "visible"}
    runner = CommandRunner(environ, withheld={"GITHUB_TOKEN"})
    script = "import os; print(os.environ.get('GITHUB_TOKEN'), os.environ.get('SAFE_VALUE'))"
    assert runner.run(sys.executable, "-c", script).stdout.split() == ["None", "visible"]


def test_failures_raise_with_the_output_tail() -> None:
    script = "import sys; print('boom', file=sys.stderr); sys.exit(3)"
    with pytest.raises(CommandError) as raised:
        CommandRunner(os.environ).run(sys.executable, "-c", script)
    assert "exit 3" in str(raised.value)
    assert "boom" in str(raised.value)


def test_timeouts_raise() -> None:
    with pytest.raises(CommandError) as raised:
        CommandRunner(os.environ).run(
            sys.executable, "-c", "import time; time.sleep(5)", timeout=0.2
        )
    assert "timed out" in str(raised.value)


def test_stream_relays_output_and_fails_on_error(caplog: pytest.LogCaptureFixture) -> None:
    runner = CommandRunner(os.environ)
    with caplog.at_level("INFO", logger="k3d_ci"):
        runner.stream(sys.executable, "-c", "print('line one'); print('line two')")
    assert "line one" in caplog.text
    assert "line two" in caplog.text
    with pytest.raises(CommandError):
        runner.stream(sys.executable, "-c", "raise SystemExit(4)")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("kind: SealedSecret\n", True),
        ("kind:SealedSecret", True),
        ("  kind: \tSealedSecret", True),
        ("kind: Secret\nkind: ConfigMap\n", False),
        ("# kind: SealedSecret in a comment", True),  # grep semantics: any line matches
        ("kind: Pod, kind: SealedSecret", True),  # a later occurrence on the same line
        ("kind:\nSealedSecret", False),  # never across lines
    ],
)
def test_mentions_kind(text: str, expected: bool) -> None:
    assert mentions_kind(text, "SealedSecret") is expected


def test_sets_field_allows_spaces_only() -> None:
    assert sets_field("  gatewayClassName:   cilium\n", "gatewayClassName", "cilium")
    assert not sets_field("gatewayClassName:\tcilium", "gatewayClassName", "cilium")
    assert not sets_field("gatewayClassName: nginx", "gatewayClassName", "cilium")
