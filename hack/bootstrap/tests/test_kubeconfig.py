# pyright: basic
"""`homelab-bootstrap kubeconfig`: from the R2 state to a private file, under the HomeLab lock."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from conftest import SECRETS, FakeRunner, FakeShell, MemoryStore
from homelab_bootstrap import cli, state_store
from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.kubeconfig import (
    Destination,
    KubeconfigExporter,
    usage_hint,
    validate,
)
from homelab_bootstrap.proc import Result
from homelab_bootstrap.redact import REDACTOR

GOOD = """apiVersion: v1
kind: Config
clusters:
  - name: prod
    cluster: {server: "https://10.10.4.11:6443"}
users:
  - name: admin
    user: {client-key-data: S0VZLU1BVEVSSUFM}
contexts:
  - name: admin@prod
    context: {cluster: prod, user: admin}
current-context: admin@prod
"""


def runner_with(output: str, *, seen: list | None = None) -> FakeRunner:
    def handler(tool, args, _stdin, env):
        if tool == "tofu" and args[:2] == ("output", "-raw"):
            if seen is not None:
                seen.append(dict(env))
            return Result(0, output, "")
        return Result(0, "", "")

    return FakeRunner(environ={}, handler=handler)


def export(make_context, tmp_path, output=GOOD, destination=None, seen=None):
    ctx = make_context(FakeShell(lambda *_: Result(0, "", "")), runner_with(output, seen=seen))
    target = destination or tmp_path / "home" / ".kube" / "homelab-prod.yaml"
    return KubeconfigExporter(ctx, Destination(target)).export(), target, ctx


# ── export ───────────────────────────────────────────────────────────────────────────────


def test_the_kubeconfig_is_saved_private_in_a_private_directory(make_context, tmp_path):
    path, target, _ = export(make_context, tmp_path)
    assert path == target and target.read_text() == GOOD
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_only_outputs_are_read_so_no_proxmox_credentials_are_used(make_context, tmp_path):
    seen: list = []
    export(make_context, tmp_path, seen=seen)
    env = seen[0]
    assert env["TF_VAR_proxmox_api_token"] == "unused-only-outputs-are-read"
    assert env["TF_VAR_tf_state_passphrase"] == SECRETS["tofu"]
    assert "SSH_AUTH_SOCK" not in env


def test_an_existing_file_is_replaced_atomically(make_context, tmp_path):
    target = tmp_path / "k.yaml"
    target.write_text("old")
    target.chmod(0o644)
    export(make_context, tmp_path, destination=target)
    assert target.read_text() == GOOD and stat.S_IMODE(target.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.glob(".k.yaml.*")] == []  # no temp file left


def test_the_content_is_registered_so_it_can_never_be_logged(make_context, tmp_path):
    export(make_context, tmp_path)
    assert "S0VZLU1BVEVSSUFM" not in REDACTOR.mask_registered(GOOD)


@pytest.mark.parametrize("output", ["", "Error: no outputs", "kind: Pod\n", "- a\n- b\n", ": : :"])
def test_anything_that_is_not_a_kubeconfig_is_refused_and_nothing_is_written(
    make_context, tmp_path, output
):
    target = tmp_path / "k.yaml"
    with pytest.raises(ConfigurationError):
        export(make_context, tmp_path, output=output, destination=target)
    assert not target.exists()


def test_a_kubeconfig_without_users_is_refused():
    with pytest.raises(ConfigurationError, match="users"):
        validate("kind: Config\nclusters: [a]\ncontexts: [b]\nusers: []\n")


# ── destination safety ───────────────────────────────────────────────────────────────────


def test_a_symlink_destination_is_refused(tmp_path):
    real = tmp_path / "real"
    real.write_text("x")
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    with pytest.raises(ConfigurationError, match="symlink"):
        Destination(link).check()
    assert real.read_text() == "x"


def test_a_directory_destination_is_refused(tmp_path):
    with pytest.raises(ConfigurationError, match="not a file"):
        Destination(tmp_path).check()


def test_a_cloud_synced_folder_is_refused(tmp_path):
    with pytest.raises(ConfigurationError, match="cloud-synced"):
        Destination(tmp_path / "OneDrive" / "k.yaml").check()


# ── what the operator is told ────────────────────────────────────────────────────────────


def test_the_hint_shows_the_export_command():
    path = Path.home() / ".kube" / "homelab-prod.yaml"
    text = usage_hint(path, None)
    assert "export KUBECONFIG=~/.kube/homelab-prod.yaml" in text
    assert "kubectl get nodes" in text and "cluster-admin" in text


def test_the_hint_notices_when_the_file_is_already_in_use():
    path = Path.home() / ".kube" / "homelab-prod.yaml"
    assert "already includes it" in usage_hint(path, f"/x/config:{path}")


# ── the command: the HomeLab lock is held while the state is read ────────────────────────


def test_the_command_holds_the_lock_while_reading_and_releases_it(
    tmp_path, monkeypatch, r2_bucket: MemoryStore, inputs, capsys
):
    during: list[bool] = []

    def handler(tool, args, _stdin, _env):
        if tool == "tofu" and args[:2] == ("output", "-raw"):
            during.append(state_store.LOCK_KEY in r2_bucket.objects)
            return Result(0, GOOD, "")
        return Result(0, "", "")

    monkeypatch.setattr(cli, "Runner", lambda *_a, **_k: FakeRunner(environ={}, handler=handler))
    monkeypatch.setattr(cli.prereqs, "ensure", lambda *_a, **_k: None)
    monkeypatch.setattr(cli, "read_inputs", lambda *_a, **_k: inputs)
    target = tmp_path / "out" / "homelab-prod.yaml"
    code = cli.main(
        ["kubeconfig", str(tmp_path / "in.gpg"), "--output", str(target),
         "--workdir", str(tmp_path / "w")]
    )  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0 and during == [True]
    assert state_store.LOCK_KEY not in r2_bucket.objects
    assert target.read_text() == GOOD
    assert f"export KUBECONFIG={target}" in out
    assert "S0VZLU1BVEVSSUFM" not in out
    assert not (tmp_path / "w" / "state").exists()  # the state copy is shredded
    assert not (tmp_path / "w" / "kubeconfig").exists()


def test_a_bad_destination_fails_before_any_prompt(tmp_path, monkeypatch, capsys):
    def no_prompt(*_a, **_k):
        raise AssertionError("must not prompt")

    monkeypatch.setattr(cli, "read_inputs", no_prompt)
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "elsewhere")
    assert cli.main(["kubeconfig", "in.gpg", "--output", str(link)]) == 1
    assert "symlink" in capsys.readouterr().out
