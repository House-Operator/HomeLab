# pyright: basic
from __future__ import annotations

import os
from pathlib import Path

import pytest

from homelab_bootstrap import cli, phases
from homelab_bootstrap.errors import ConfigurationError


def test_children_never_inherit_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "AWS_SECRET_ACCESS_KEY",
        "SSH_AUTH_SOCK",
        "KUBECONFIG",
        "VAULT_TOKEN",
        "GITHUB_TOKEN",
    ):
        monkeypatch.setenv(name, "leak")
    env = cli.clean_environment()
    assert "PATH" in env
    assert not {
        "AWS_SECRET_ACCESS_KEY",
        "SSH_AUTH_SOCK",
        "KUBECONFIG",
        "VAULT_TOKEN",
        "GITHUB_TOKEN",
    } & set(env)
    assert "leak" not in env.values()


def test_phase_selection_is_ordered_and_validated() -> None:
    assert phases.select([]) == list(phases.PHASE_NAMES)
    assert phases.select(["vault", "proxmox"]) == ["proxmox", "vault"]
    with pytest.raises(ConfigurationError, match="unknown phase"):
        phases.select(["nope"])


def test_cluster_only_phases_do_not_need_ssh() -> None:
    assert {"platform", "vault", "appdata"} <= phases.OFFLINE_PHASES
    assert not {"proxmox", "runner", "infrastructure"} & phases.OFFLINE_PHASES


def test_run_without_a_terminal_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "is_interactive", lambda: False)
    monkeypatch.setattr(cli.prereqs, "ensure", lambda *_a, **_k: None)  # host-independent
    encrypted = tmp_path / "in.gpg"
    encrypted.write_bytes(b"x")
    code = cli.main(["run", str(encrypted), "--plan", "--workdir", str(tmp_path / "w")])
    assert code == 1
    assert "terminal" in capsys.readouterr().out


def test_unexpected_errors_print_no_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_args: object) -> int:
        raise RuntimeError("kaboom hunter2")

    from homelab_bootstrap.redact import REDACTOR

    REDACTOR.register("hunter2")
    monkeypatch.setattr(cli, "cmd_validate", boom)
    parser = cli.parser()
    args = parser.parse_args(["secrets", "validate", str(tmp_path / "x")])
    args.func = boom
    monkeypatch.setattr(cli, "parser", type("P", (), {"parse_args": lambda *_a, **_k: args}))
    code = cli.main([])
    out = capsys.readouterr().out
    assert code == 2
    assert "Traceback" not in out
    assert "hunter2" not in out


def test_nest_builds_the_yaml_structure() -> None:
    assert cli.nest({"a.b": 1, "a.c": 2, "d": 3}) == {"a": {"b": 1, "c": 2}, "d": 3}


def test_every_prompted_field_exists_in_the_schema() -> None:
    """`secrets init` must only ask for fields the validator accepts."""
    from ruamel.yaml import YAML

    from conftest import INPUT_YAML
    from homelab_bootstrap.inputs import Inputs

    document = YAML(typ="safe").load(INPUT_YAML)
    for dotted, _prompt, _hidden, _default in cli.FIELDS:
        node = document
        for key in dotted.split("."):
            assert key in node, f"{dotted} is not in the schema fixture"
            node = node[key]
    assert Inputs.model_validate(document)
    assert os.environ  # sanity


def test_the_command_is_house_operator(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.COMMAND == "house-operator"
    assert cli.parser().prog == "house-operator"
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["-h"])
    assert "usage: house-operator" in capsys.readouterr().out


@pytest.mark.parametrize("shell", cli.SHELLS)
def test_completion_prints_code_for_the_command(
    shell: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["completion", shell]) == 0
    assert "house-operator" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("line", "wanted"),
    [("house-operator ku", "kubeconfig"), ("house-operator run x.gpg --phase pl", "platform")],
)
def test_tab_completion_offers_the_subcommands_and_phases(
    tmp_path: Path, line: str, wanted: str
) -> None:
    """Drive the real program the way a shell does (argcomplete answers on file descriptor 8)."""
    import subprocess
    import sys

    answer = tmp_path / "answer"
    env = {
        **os.environ,
        "_ARGCOMPLETE": "1",
        "_ARGCOMPLETE_IFS": "\n",
        "COMP_LINE": line,
        "COMP_POINT": str(len(line)),
    }
    subprocess.run(
        ["bash", "-c", f'"{sys.executable}" -m homelab_bootstrap.cli 8>"{answer}" 9>/dev/null'],
        env=env,
        check=True,
        capture_output=True,
        timeout=60,
    )
    assert wanted in answer.read_text().split()


def complete(line: str, cwd: Path, answer: Path) -> list[str]:
    import subprocess
    import sys

    env = {
        **os.environ,
        "_ARGCOMPLETE": "1",
        "_ARGCOMPLETE_IFS": "\n",
        "COMP_LINE": line,
        "COMP_POINT": str(len(line)),
    }
    subprocess.run(
        ["bash", "-c", f'"{sys.executable}" -m homelab_bootstrap.cli 8>"{answer}" 9>/dev/null'],
        env=env, cwd=cwd, check=True, capture_output=True, timeout=60,
    )  # fmt: skip
    return answer.read_text().split()


def test_the_input_argument_completes_gpg_files_and_directories_only(tmp_path: Path) -> None:
    work = tmp_path / "w"
    work.mkdir()
    for name in ("in.yaml.gpg", "notes.txt", "other.yaml", "README.md"):
        (work / name).write_text("x")
    (work / "sub").mkdir()
    for command in ("run", "kubeconfig", "secrets validate"):
        offered = complete(f"house-operator {command} ", work, tmp_path / "answer")
        assert "in.yaml.gpg" in offered and "sub/" in offered
        assert not {"notes.txt", "other.yaml", "README.md"} & set(offered)


def test_directory_options_complete_directories_only(tmp_path: Path) -> None:
    work = tmp_path / "w"
    work.mkdir()
    (work / "plain.txt").write_text("x")
    (work / "dir").mkdir()
    offered = complete("house-operator run in.gpg --workdir ", work, tmp_path / "answer")
    assert "dir/" in offered and "plain.txt" not in offered
