# pyright: basic
from __future__ import annotations

import json
import os
import signal
import stat
from pathlib import Path

import pytest

from fakes import (  # noqa: F401 - fixtures are imported so pytest finds them
    SEALED_KEY,
    SECRETS,
    FakeRunner,
    FakeSocket,
    FakeVault,
    _redactor,
    assert_no_secret_in_argv,
    env,
    lock_bucket,
    make_zip,
    repo,
)
from homelab_backup import apps, cli, cluster, config
from homelab_backup.session import _terminate, open_session
from homelab_backup.vault import VaultClient, github_oidc_token
from homelab_bootstrap.console import configure_logging
from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.state_store import LOCK_KEY, StateLockedError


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
    assert args[0] == "backup" and "--stdin" in args
    assert args[args.index("--stdin-filename") + 1] == "zigbee2mqtt-backup.zip"
    assert "--tag" in args and "app" in args and "zigbee2mqtt" in args
    assert data == socket.zip_bytes
    prunes = [c for c in runner.calls if c.tool == "restic" and c.args[0] == "forget"]
    assert prunes and "app" in prunes[-1].args and "--prune" in prunes[-1].args
    # a stale lock must neither fail the retention step nor be broken forcibly
    restic_calls = [c.args for c in runner.calls if c.tool == "restic"]
    names = [a[0] for a in restic_calls]
    assert names.index("unlock") < names.index("forget")
    assert all("--remove-all" not in a for a in restic_calls)
    assert all("--retry-lock" in a for a in restic_calls if a[0] in ("backup", "forget"))
    assert_no_secret_in_argv(runner)


def test_apps_needs_no_kubernetes_access(env, repo):
    vault, runner, socket = FakeVault(), FakeRunner(environ={}), FakeSocket()
    with session_for(config.ROLE_APPS, env, repo, vault, runner) as session:
        apps.backup_apps(session, open_socket=socket.opener())
    assert not any(c.tool == "kubectl" for c in runner.calls)
    assert not [p for p in vault.requests if "kubernetes/" in p[1]]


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


def test_cluster_needs_no_kubernetes_credential(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    modes = {}
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
        modes["talosconfig"] = stat.S_IMODE((session.workdir / "talosconfig").stat().st_mode)
    assert not any(c.tool == "kubectl" for c in runner.calls)
    assert not [p for p in vault.requests if "kubernetes/" in p[1]]
    assert modes["talosconfig"] == 0o600
    assert not workdirs(env)  # the whole session directory is shredded


def test_cluster_backs_up_three_artifacts_with_the_old_tags_and_names(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)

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


def test_sealed_key_export_holds_every_key_and_reads_nothing_else(env, repo):
    import base64

    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
    exported = json.loads(
        dict((Path(a[-1]).name, d) for a, d in runner.backed_up)["sealed-secrets-key.yaml"]
    )
    assert exported["kind"] == "List"
    assert [i["metadata"]["name"] for i in exported["items"]] == [
        "sealed-secrets-keyabc",
        "sealed-secrets-keyxyz",
    ]
    for item in exported["items"]:  # plain and base64-encoded KV values both end up as PEM
        assert base64.b64decode(item["data"]["tls.key"]).decode() == SEALED_KEY
        assert item["metadata"]["namespace"] == "kube-system"
        assert item["metadata"]["labels"] == {
            "sealedsecrets.bitnami.com/sealed-secrets-key": "active"
        }
    assert not [p for p in vault.requests if "grafana-admin" in p[1]]  # policy-wise off limits


def test_a_stale_key_copy_warns_but_still_backs_up(env, repo, capsys):
    from homelab_bootstrap.console import configure_logging

    configure_logging(verbose=False)
    vault, runner = FakeVault(), FakeRunner(environ={}, key_age_days=60)
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
    out = capsys.readouterr().out
    assert "::warning::the newest sealed-secrets key in Vault KV is 60 days old" in out
    assert len(runner.backed_up) == 3


@pytest.mark.parametrize(("age", "expected"), [(10, None), (None, "could not determine")])
def test_fresh_or_unreadable_key_age(env, repo, capsys, age, expected):
    from homelab_bootstrap.console import configure_logging

    configure_logging(verbose=False)
    vault, runner = FakeVault(), FakeRunner(environ={}, key_age_days=age)
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
    out = capsys.readouterr().out
    assert "days old" not in out
    assert (expected in out) if expected else ("::warning::" not in out)


def test_no_sealed_key_in_vault_is_an_error(env, repo):
    vault, runner = FakeVault(no_sealed_keys=True), FakeRunner(environ={})
    with (
        pytest.raises(BootstrapError, match=r"no sealed-secrets-key\* in KV"),
        session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session,
    ):
        cluster.backup_cluster(session)
    assert runner.backed_up == []
    assert vault.revoked and not workdirs(env)


def test_non_pem_key_material_is_refused_without_echoing_it():
    with pytest.raises(BootstrapError) as raised:
        cluster._pem("do-not-print-this", cluster.KEY_MARK, "tls.key", "sealed-secrets-keyq")
    assert "do-not-print-this" not in str(raised.value)
    assert "sealed-secrets-keyq" in str(raised.value)


def test_talosconfig_and_snapshots_exist_only_during_the_session(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner) as session:
        cluster.backup_cluster(session)
        assert (session.workdir / "talosconfig").exists()
        assert (session.workdir / "dr" / "talos-etcd.snap").exists()
    assert not workdirs(env)


def test_token_is_revoked_and_files_shredded_on_error(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})

    def failing_job() -> None:
        with session_for(config.ROLE_APPS, env, repo, vault, runner) as session:
            (session.workdir / "talosconfig").write_text("secret material")
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        failing_job()
    assert vault.revoked
    assert not workdirs(env)


def test_revoke_failure_still_shreds(env, repo):
    vault, runner = FakeVault(revoke_status=500), FakeRunner(environ={})
    with session_for(config.ROLE_APPS, env, repo, vault, runner) as session:
        (session.workdir / "talosconfig").write_text("secret material")
    assert not vault.revoked
    assert not workdirs(env)


def test_sigterm_unwinds_through_cleanup(env, repo):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with (
        pytest.raises(SystemExit) as raised,
        session_for(config.ROLE_APPS, env, repo, vault, runner) as session,
    ):
        (session.workdir / "talosconfig").write_text("secret material")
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
    assert '"kubectl"' not in sources  # no Kubernetes credential anywhere in the tool


def test_cluster_settings_come_from_the_tfvars(repo):
    cluster_cfg = config.read_cluster(repo)
    assert cluster_cfg.vip == "10.10.4.16"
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


# ── the shared R2 lock ───────────────────────────────────────────────────────────────


def held_by_someone_else(bucket, owner="github-run-1-1"):
    bucket.put(LOCK_KEY, json.dumps({"owner": owner, "created": int(bucket.clock.now)}).encode())


def test_the_job_holds_the_r2_lock_only_while_it_runs(env, repo, lock_bucket):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner):
        held = json.loads(lock_bucket.get(LOCK_KEY).body)
        assert held["owner"] == "github-run-4242-1"
    assert lock_bucket.get(LOCK_KEY) is None
    assert vault.revoked


def test_a_job_waits_for_the_lock_instead_of_failing(env, repo, lock_bucket):
    held_by_someone_else(lock_bucket)
    clock = lock_bucket.clock
    clock.on_sleep.append(lambda: lock_bucket.delete(LOCK_KEY) if len(clock.sleeps) == 3 else None)
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_APPS, env, repo, vault, runner):
        assert json.loads(lock_bucket.get(LOCK_KEY).body)["owner"] == "github-run-4242-1"
    assert len(clock.sleeps) == 3
    assert lock_bucket.get(LOCK_KEY) is None


def test_a_job_gives_up_after_five_minutes_and_leaves_the_other_lock_alone(env, repo, lock_bucket):
    held_by_someone_else(lock_bucket)
    vault, runner = FakeVault(), FakeRunner(environ={})

    def job() -> None:
        with session_for(config.ROLE_APPS, env, repo, vault, runner):
            pytest.fail("the job must not run without the lock")

    with pytest.raises(StateLockedError, match="300s"):
        job()
    assert sum(lock_bucket.clock.sleeps) == 300
    assert json.loads(lock_bucket.get(LOCK_KEY).body)["owner"] == "github-run-1-1"
    assert vault.revoked  # the Vault token is still revoked
    assert workdirs(env) == []


def test_the_lock_is_released_when_the_job_fails(env, repo, lock_bucket):
    vault, runner = FakeVault(), FakeRunner(environ={})

    def failing_job() -> None:
        with session_for(config.ROLE_CLUSTER, env, repo, vault, runner):
            raise BootstrapError("boom")

    with pytest.raises(BootstrapError):
        failing_job()
    assert lock_bucket.get(LOCK_KEY) is None


def test_the_r2_secret_never_reaches_argv_or_logs_through_the_lock(env, repo, capsys):
    vault, runner = FakeVault(), FakeRunner(environ={})
    with session_for(config.ROLE_CLUSTER, env, repo, vault, runner):
        pass
    assert_no_secret_in_argv(runner)
    assert SECRETS["r2_secret"] not in capsys.readouterr().out
