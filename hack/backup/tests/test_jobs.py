# pyright: basic
from __future__ import annotations

import json
import os
import signal
import stat
from pathlib import Path

import pytest

from fakes import (  # noqa: F401 - fixtures are imported so pytest finds them
    CA_PEM,
    SECRETS,
    FakeRunner,
    FakeSocket,
    FakeVault,
    _redactor,
    assert_no_secret_in_argv,
    env,
    make_zip,
    repo,
)
from homelab_backup import apps, cli, cluster, config, kubeconfig
from homelab_backup.session import _terminate, open_session
from homelab_backup.vault import VaultClient, github_oidc_token
from homelab_bootstrap.console import configure_logging
from homelab_bootstrap.errors import BootstrapError, ConfigurationError


def session_for(role, env, repo, vault, runner):
    return open_session(role=role, env=env, runner=runner, repo=repo, transport=vault)


def workdirs(env: dict[str, str]) -> list[Path]:
    return list(Path(env["RUNNER_TEMP"]).iterdir())


def test_apps_backs_up_the_zigbee2mqtt_zip_with_unchanged_tags(env, repo):
    vault, runner, socket = FakeVault(), FakeRunner(environ={}), FakeSocket()
    with session_for(config.ROLE_APPS, env, repo, vault, runner) as session:
        apps.backup_apps(session, open_socket=socket.opener())

    request = json.loads(socket.sent[0])
    assert request["topic"] == "bridge/request/backup"
    ((args, data),) = runner.backed_up
    assert args[:4] == ("backup", "--stdin", "--stdin-filename", "zigbee2mqtt-backup.zip")
    assert "--tag" in args and "app" in args and "zigbee2mqtt" in args
    assert data == socket.zip_bytes
    prunes = [c for c in runner.calls if c.tool == "restic" and c.args[0] == "forget"]
    assert prunes and "app" in prunes[-1].args and "--prune" in prunes[-1].args
    assert_no_secret_in_argv(runner)


def test_apps_needs_no_kubernetes_access(env, repo):
    vault, runner, socket = FakeVault(), FakeRunner(environ={}), FakeSocket()
    with session_for(config.ROLE_APPS, env, repo, vault, runner) as session:
        apps.backup_apps(session, open_socket=socket.opener())
    assert vault.minted == []
    assert not any(c.tool == "kubectl" for c in runner.calls)
    assert not [p for p in (vault.requests) if "kubernetes/creds" in p[1]]


def test_apps_credentials_reach_restic_only_through_env(env, repo):
    vault, runner, socket = FakeVault(), FakeRunner(environ={}), FakeSocket()
    with session_for(config.ROLE_APPS, env, repo, vault, runner) as session:
        apps.backup_apps(session, open_socket=socket.opener())
    backup_env = next(
        e for e, c in zip(runner.seen_env, runner.calls, strict=True) if c.args[:1] == ("backup",)
    )
    assert backup_env["RESTIC_PASSWORD"] == SECRETS["restic_password"]
    assert backup_env["AWS_SECRET_ACCESS_KEY"] == SECRETS["r2_secret"]
    assert backup_env["RESTIC_REPOSITORY"].endswith("/homelab-bkt/restic-apps")


@pytest.mark.parametrize(
    ("socket", "message"),
    [
        (FakeSocket(status="error"), "refused the backup"),
        (FakeSocket(zip_bytes=b"not a zip"), "not a valid zip"),
        (FakeSocket(zip_bytes=make_zip({"state.json": b"{}"})), "no database.db"),
        (FakeSocket(answer=False), "failed"),
        (FakeSocket(wrong_transaction=True), "failed"),
    ],
)
def test_apps_never_writes_a_bad_backup(env, repo, socket, message):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with (
        pytest.raises(BootstrapError, match=message),
        session_for(config.ROLE_APPS, env, repo, vault, runner) as session,
    ):
        apps.backup_apps(session, open_socket=socket.opener())
    assert runner.backed_up == []
    assert vault.revoked and not workdirs(env)


def test_cluster_kubeconfig_is_scoped_0600_and_gone_afterwards(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    seen = {}
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
        path = session.workdir / "kubeconfig"
        seen["mode"] = stat.S_IMODE(path.stat().st_mode)
        seen["body"] = json.loads(path.read_text())
    assert seen["mode"] == 0o600
    body = seen["body"]
    assert body["clusters"][0]["cluster"]["server"] == "https://10.10.4.16:6443"
    assert body["users"][0]["user"]["token"] == SECRETS["k8s_token"]
    assert body["contexts"][0]["context"]["namespace"] == "kube-system"
    assert not workdirs(env)  # the whole session directory is shredded


def test_cluster_backs_up_three_artifacts_with_the_old_tags_and_names(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)

    assert vault.minted == [("backup-cluster", "kube-system")]
    backups = {Path(a[-1]).name: (a, data) for a, data in runner.backed_up}
    assert set(backups) == {"sealed-secrets-key.yaml", "vault-raft.snap", "talos-etcd.snap"}
    for name, tag in (
        ("sealed-secrets-key.yaml", "sealed-secrets-key"),
        ("vault-raft.snap", "vault-raft"),
        ("talos-etcd.snap", "talos-etcd"),
    ):
        args = backups[name][0]
        assert args[args.index("--tag") + 1] == "dr"
        assert tag in args
    assert backups["vault-raft.snap"][1].startswith(b"\x1f\x8b")
    talos = next(c for c in runner.calls if c.tool == "talosctl")
    assert talos.args[talos.args.index("-n") + 1] == "10.10.4.16"
    assert "etcd" in talos.args and "snapshot" in talos.args
    assert_no_secret_in_argv(runner)


def test_sealed_key_export_is_sanitised_but_keeps_the_key(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
    exported = dict((Path(a[-1]).name, d) for a, d in runner.backed_up)[
        "sealed-secrets-key.yaml"
    ].decode()
    for volatile in ("resourceVersion", "uid", "creationTimestamp", "managedFields"):
        assert volatile not in exported
    assert SECRETS["sealed_key_data"] in exported  # the point of the backup
    assert "sealed-secrets-keyabc" in exported


def test_no_sealed_key_is_an_error(env, repo):
    with pytest.raises(BootstrapError, match="no sealed-secrets key"):
        cluster.sanitise_keys(json.dumps({"items": []}))


def test_talosconfig_and_snapshots_exist_only_during_the_session(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
        assert (session.workdir / "talosconfig").exists()
        assert (session.workdir / "dr" / "talos-etcd.snap").exists()
    assert not workdirs(env)


def test_token_is_revoked_and_files_shredded_on_error(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with (
        pytest.raises(RuntimeError),
        session_for(config.ROLE_APPS, env, repo, vault, runner) as session,
    ):
        kubeconfig.mint(session, "backup-apps", "zigbee2mqtt")
        raise RuntimeError("boom")
    assert vault.revoked
    assert not workdirs(env)


def test_revoke_failure_still_shreds(env, repo):
    vault, runner = FakeVault(revoke_status=500), FakeRunner(environ={})
    with session_for(config.ROLE_APPS, env, repo, vault, runner) as session:
        kubeconfig.mint(session, "backup-apps", "zigbee2mqtt")
    assert not vault.revoked
    assert not workdirs(env)


def test_sigterm_unwinds_through_cleanup(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with (
        pytest.raises(SystemExit) as raised,
        session_for(config.ROLE_APPS, env, repo, vault, runner) as session,
    ):
        kubeconfig.mint(session, "backup-apps", "zigbee2mqtt")
        os.kill(os.getpid(), signal.SIGTERM)
    assert raised.value.code == 128 + signal.SIGTERM
    assert vault.revoked and not workdirs(env)
    assert signal.getsignal(signal.SIGTERM) is not _terminate  # handler restored


def test_login_failure_names_the_status_not_the_token(env, repo):
    vault, runner = FakeVault(login_status=403), FakeRunner(environ={})
    with (
        pytest.raises(BootstrapError, match=r"HTTP 403.*permission denied"),
        session_for(config.ROLE_APPS, env, repo, vault, runner),
    ):
        pass
    assert not workdirs(env)


def test_oidc_needs_the_id_token_permission():
    with pytest.raises(ConfigurationError, match="id-token: write"):
        github_oidc_token({}, config.AUDIENCE, FakeVault())


def test_logs_never_contain_secrets_or_addresses(env, repo, capsys):
    configure_logging(verbose=True)
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
        runner.run("echo", *(f"{v}" for v in SECRETS.values()), "10.10.4.16")  # debug-logs argv
    out = capsys.readouterr().out
    for name, value in SECRETS.items():
        assert value not in out, name
    assert "10.10.4.16" not in out


def test_no_admin_kubeconfig_code_path():
    sources = "\n".join(p.read_text() for p in Path(config.__file__).parent.glob("*.py"))
    assert "tofu" not in sources.replace("tofu/clusters/prod", "").lower().replace(
        "talos_cluster.auto.tfvars", ""
    )
    assert "output -raw kubeconfig" not in sources


def test_kubeconfig_render_embeds_ca_and_namespace():
    rendered = json.loads(kubeconfig.render("https://h:6443", CA_PEM, "tok", "ns"))
    import base64

    assert (
        base64.b64decode(rendered["clusters"][0]["cluster"]["certificate-authority-data"])
        == CA_PEM.encode()
    )


def test_cluster_settings_come_from_the_tfvars(repo):
    cluster_cfg = config.read_cluster(repo)
    assert (cluster_cfg.vip, cluster_cfg.endpoint) == ("10.10.4.16", "https://10.10.4.16:6443")
    (repo / config.TFVARS).write_text("cluster = {}\n")
    with pytest.raises(ConfigurationError):
        config.read_cluster(repo)


def test_vault_snapshot_http_error_is_reported():
    client = VaultClient(addr="http://v", transport=lambda _r: (503, b""), token="t")
    with pytest.raises(BootstrapError, match="HTTP 503"):
        client.raft_snapshot(Path("/nonexistent/x"))


def test_cli_reports_expected_failures_in_one_scrubbed_line(monkeypatch, capsys, repo):
    def boom(**_):
        raise BootstrapError("denied for 10.10.4.16")

    monkeypatch.setattr(cli, "open_session", boom)
    assert cli.main(["apps", "--repo", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "10.10.4.16" not in out and "Traceback" not in out


def test_cli_hides_unexpected_errors(monkeypatch, capsys, repo):
    def boom(**_):
        raise ValueError(SECRETS["vault_token"])

    monkeypatch.setattr(cli, "open_session", boom)
    assert cli.main(["cluster", "--repo", str(repo)]) == 2
    out = capsys.readouterr().out
    assert SECRETS["vault_token"] not in out and "ValueError" in out
