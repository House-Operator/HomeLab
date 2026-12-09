# pyright: basic
"""Cluster, Vault and app-data steps against scripted kubectl/helm/restic answers."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from pydantic import SecretStr

from conftest import PEM_APP, FakeRunner, FakeShell, assert_no_secret_in_argv
from homelab_bootstrap import appdata, cluster, vault
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import BootstrapError, GuidedStepError
from homelab_bootstrap.proc import Result
from homelab_bootstrap.repo import chart_of, gateway_crds, gateway_version
from homelab_bootstrap.state_store import StateConflictError, StateLockedError

OK = Result(0, "", "")


def b64(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


@pytest.fixture
def ctx_factory(make_context, tmp_path: Path):
    def build(handler, **kwargs) -> tuple[Context, FakeRunner, FakeShell]:
        runner = FakeRunner(environ={}, handler=handler)
        shell = FakeShell(lambda *_: OK)
        ctx = make_context(shell, runner, **kwargs)
        kubeconfig = tmp_path / "kubeconfig"
        kubeconfig.write_text("fake")
        ctx.kubeconfig = kubeconfig
        ctx.api_token = SecretStr("tofu@pve!provider=11111111-2222-3333-4444-555555555555")
        return ctx, runner, shell

    return build


# ── repo facts ────────────────────────────────────────────────────────────────────────


def test_chart_versions_come_from_the_applications(make_context) -> None:
    ctx = make_context(FakeShell(lambda *_: OK))
    chart = chart_of(ctx.repo / cluster.ARGOCD_APP)
    assert chart.name == "argo-cd"
    assert chart.version.count(".") == 2
    assert gateway_version(gateway_crds(ctx.repo)).startswith("v1.")


# ── platform ──────────────────────────────────────────────────────────────────────────


def platform_handler(ctx_repo: Path, *, in_sync: bool):
    cilium = chart_of(ctx_repo / cluster.CILIUM_APP)
    argo = chart_of(ctx_repo / cluster.ARGOCD_APP)
    crd_version = gateway_version(gateway_crds(ctx_repo))

    def handler(
        tool: str, args: Sequence[str], stdin: str | None, env: Mapping[str, str]
    ) -> Result:
        line = " ".join(args)
        if tool == "helm" and args[0] == "list":
            release = args[args.index("--filter") + 1].strip("^$")
            chart = cilium if release == "cilium" else argo
            if not in_sync:
                return Result(0, "[]", "")
            return Result(
                0,
                json.dumps(
                    [
                        {
                            "name": release,
                            "status": "deployed",
                            "chart": f"{chart.name}-{chart.version}",
                        }
                    ]
                ),
                "",
            )
        if tool == "kubectl" and "get crd" in line:
            return Result(0, crd_version if in_sync else "", "")
        if tool == "kubectl" and args[:3] == ("-n", "argocd", "get") and "repo-homelab" in line:
            if not in_sync:
                return Result(1, "", "NotFound")
            data = {
                "type": "git", "url": "https://github.com/House-Operator/HomeLab.git",
                "githubAppID": "12345", "githubAppInstallationID": "67890",
                "githubAppPrivateKey": PEM_APP,
            }  # fmt: skip
            return Result(0, json.dumps({"data": {k: b64(v) for k, v in data.items()}}), "")
        if tool == "kubectl" and args[0] == "diff":
            return Result(0 if in_sync else 1, "", "")
        if tool == "restic" and args[0] == "snapshots":
            return Result(0, '[{"id":"abc"}]', "")
        if tool == "restic" and args[0] == "restore":
            target = Path(args[args.index("--target") + 1])
            (target / "x").mkdir(parents=True, exist_ok=True)
            (target / "x" / "sealed-secrets-key.yaml").write_text("kind: List\n")
        return OK

    return handler


def test_platform_second_run_makes_no_changes(ctx_factory, make_context) -> None:
    repo = make_context(FakeShell(lambda *_: OK)).repo
    ctx, runner, shell = ctx_factory(platform_handler(repo, in_sync=True))
    cluster.bootstrap_platform(ctx)
    assert runner.mutating_calls() == []
    assert_no_secret_in_argv(runner, shell)


APPLICATIONS = "applications.argoproj.io"  # a kubectl resource name, compared for equality


def test_charts_argocd_already_manages_are_not_touched_by_helm(ctx_factory, make_context) -> None:
    """Argo CD self-manages (and Renovate bumps) its own chart: helm must not upgrade it."""
    repo = make_context(FakeShell(lambda *_: OK)).repo
    base = platform_handler(repo, in_sync=True)

    def handler(tool, args, stdin, env) -> Result:
        if tool == "helm" and args[0] == "list":
            return Result(0, "[]", "")  # no helm release at the repo's chart version
        if (
            tool == "kubectl"
            and tuple(args[:3]) == ("-n", "argocd", "get")
            and args[3] == APPLICATIONS
        ):
            return Result(0, f"application/{args[4]}\n", "")  # `-o name` of the Application
        return base(tool, args, stdin, env)

    ctx, runner, _ = ctx_factory(handler)
    cluster.bootstrap_platform(ctx)
    assert ("helm", "upgrade") not in [(c.tool, c.args[0]) for c in runner.calls]
    assert runner.mutating_calls() == []


def test_platform_fresh_cluster_applies_everything_once_with_secrets_on_stdin(
    ctx_factory, make_context
) -> None:
    repo = make_context(FakeShell(lambda *_: OK)).repo
    ctx, runner, shell = ctx_factory(platform_handler(repo, in_sync=False))
    cluster.bootstrap_platform(ctx)
    tools = [(c.tool, c.args[0]) for c in runner.mutating_calls()]
    assert ("helm", "upgrade") in tools
    assert tools.count(("helm", "upgrade")) == 2  # cilium + argocd
    applied = [c for c in runner.mutating_calls() if c.tool == "kubectl" and c.args[0] == "apply"]
    assert len(applied) >= 4  # CRDs, repo secret, sealed key, project, root
    # the repo credential reaches kubectl on stdin only
    stdin = next(s for s in runner.seen_stdin if s and "githubAppPrivateKey" in s)
    assert "RSA PRIVATE KEY" in stdin
    assert_no_secret_in_argv(runner, shell)
    # the sealed-secrets key is restored BEFORE the root app
    order = [c.args for c in runner.mutating_calls() if c.tool == "kubectl"]
    key_index = next(
        i for i, a in enumerate(order) if any(x.endswith("sealed-secrets-key.yaml") for x in a)
    )
    root_index = next(i for i, a in enumerate(order) if any(x.endswith("root.yaml") for x in a))
    assert key_index < root_index


def test_missing_sealed_secrets_key_needs_explicit_confirmation(ctx_factory, make_context) -> None:
    repo = make_context(FakeShell(lambda *_: OK)).repo
    base = platform_handler(repo, in_sync=True)

    def handler(tool, args, stdin, env) -> Result:
        if tool == "restic" and args[0] == "snapshots":
            return Result(0, "[]", "")
        return base(tool, args, stdin, env)

    ctx, _, _ = ctx_factory(handler, answers=["n"])
    with pytest.raises(BootstrapError, match="no sealed-secrets key"):
        cluster.ensure_sealed_secrets_key(ctx)
    ctx2, _, _ = ctx_factory(handler, answers=["y"])
    cluster.ensure_sealed_secrets_key(ctx2)


# ── tofu ──────────────────────────────────────────────────────────────────────────────


def tofu_handler(plan_exit: int, *, apply_writes: bytes | None = None, apply_fails: bool = False):
    """Fake tofu: `init` learns where the state file is, `apply` may write a new state to it."""
    seen: dict[str, Path] = {}

    def handler(tool, args, stdin, env) -> Result:
        if tool == "tofu" and args[0] == "init":
            seen["state"] = Path(
                next(a for a in args if a.startswith("-backend-config=path="))[21:]
            )
        if tool == "tofu" and args[0] == "plan":
            return Result(plan_exit, "Plan: 1 to add, 0 to change, 0 to destroy.\n", "")
        if tool == "tofu" and args[0] == "apply":
            if apply_writes is not None:  # tofu writes state as it goes, even if it then fails
                seen["state"].write_bytes(apply_writes)
            if apply_fails:
                return Result(1, "", "boom")
        if tool == "tofu" and args[0] == "output":
            return Result(0, "apiVersion: v1\nkind: Config\n", "")
        return OK

    return handler


def with_runner_copy(ctx, state: bytes) -> None:
    ctx.shell = FakeShell(
        lambda cmd, _stdin: (
            Result(0, f"{hashlib.sha256(state).hexdigest()}  /opt/homelab/state/prod.tfstate\n", "")
            if "sha256sum" in cmd
            else OK
        )
    )


def test_tofu_noop_when_plan_is_clean_and_state_unchanged(ctx_factory, r2_bucket) -> None:
    state = b"encrypted-state"
    r2_bucket.objects["prod.tfstate"] = state
    r2_bucket.etags["prod.tfstate"] = '"v0"'
    ctx, runner, shell = ctx_factory(tofu_handler(0))
    with_runner_copy(ctx, state)
    cluster.apply_infrastructure(ctx)
    assert runner.mutating_calls() == []
    assert ctx.shell.mutating() == []  # type: ignore[attr-defined]
    assert r2_bucket.objects == {"prod.tfstate": state}  # unchanged, and the lock is gone
    assert ctx.kubeconfig is not None
    assert ctx.kubeconfig.stat().st_mode & 0o777 == 0o600
    # credentials reach tofu only through the per-call environment
    env = next(e for e in runner.seen_env if "TF_VAR_proxmox_api_token" in e)
    assert "TF_VAR_tf_state_passphrase" in env
    assert_no_secret_in_argv(runner)
    del shell


def test_tofu_applies_only_when_the_plan_has_changes_and_backs_the_state_up(
    ctx_factory, r2_bucket
) -> None:
    r2_bucket.objects["prod.tfstate"] = b"old"
    r2_bucket.etags["prod.tfstate"] = '"v0"'
    ctx, runner, _ = ctx_factory(tofu_handler(2, apply_writes=b"new"))
    cluster.apply_infrastructure(ctx)
    assert [c.args[0] for c in runner.mutating_calls() if c.tool == "tofu"] == ["apply"]
    assert r2_bucket.objects["prod.tfstate"] == b"new"
    assert r2_bucket.keys("state-backups/") != []  # the replaced version is kept
    assert "prod.tfstate.lock" not in r2_bucket.objects


def test_first_install_creates_the_state_in_r2(ctx_factory, r2_bucket) -> None:
    ctx, _, _ = ctx_factory(tofu_handler(2, apply_writes=b"first"))
    cluster.apply_infrastructure(ctx)
    assert r2_bucket.objects == {"prod.tfstate": b"first"}


def test_tofu_plan_failure_is_an_error_and_releases_the_lock(ctx_factory, r2_bucket) -> None:
    ctx, _, _ = ctx_factory(tofu_handler(1))
    with pytest.raises(BootstrapError, match="tofu plan failed"):
        cluster.apply_infrastructure(ctx)
    assert "prod.tfstate.lock" not in r2_bucket.objects


def test_state_is_pushed_and_the_lock_released_when_the_apply_fails(ctx_factory, r2_bucket) -> None:
    ctx, _, _ = ctx_factory(tofu_handler(2, apply_writes=b"partial", apply_fails=True))
    with pytest.raises(AssertionError, match="boom"):  # the fake runner's "command failed"
        cluster.apply_infrastructure(ctx)
    assert r2_bucket.objects == {"prod.tfstate": b"partial"}


def test_nothing_runs_when_the_lock_is_held_elsewhere(ctx_factory, r2_bucket) -> None:
    r2_bucket.objects["prod.tfstate.lock"] = json.dumps(
        {"owner": "github-run-1-1", "created": time.time()}
    ).encode()
    r2_bucket.etags["prod.tfstate.lock"] = '"v0"'
    ctx, runner, _ = ctx_factory(tofu_handler(2, apply_writes=b"new"))
    with pytest.raises(StateLockedError, match="github-run-1-1"):
        cluster.apply_infrastructure(ctx)
    assert not [c for c in runner.calls if c.tool == "tofu"]
    assert "github-run-1-1" in r2_bucket.objects["prod.tfstate.lock"].decode()  # not released


def test_a_concurrent_writer_is_not_overwritten(ctx_factory, r2_bucket) -> None:
    r2_bucket.objects["prod.tfstate"] = b"old"
    r2_bucket.etags["prod.tfstate"] = '"v0"'
    handler = tofu_handler(2, apply_writes=b"ours")

    def someone_else(key: str) -> None:
        if key == "prod.tfstate" and r2_bucket.objects["prod.tfstate"] == b"old":
            r2_bucket.objects["prod.tfstate"] = b"theirs"
            r2_bucket.etags["prod.tfstate"] = '"v-other"'

    ctx, _, _ = ctx_factory(handler)
    r2_bucket.on_write.append(someone_else)
    with pytest.raises(StateConflictError):
        cluster.apply_infrastructure(ctx)
    assert r2_bucket.objects["prod.tfstate"] == b"theirs"
    saved = [k for k in r2_bucket.objects if k.startswith("prod.tfstate.conflict-")]
    assert [r2_bucket.objects[k] for k in saved] == [b"ours"]
    assert "prod.tfstate.lock" not in r2_bucket.objects


def test_plan_mode_takes_no_lock_and_writes_nothing(ctx_factory, r2_bucket) -> None:
    r2_bucket.objects["prod.tfstate"] = b"old"
    r2_bucket.etags["prod.tfstate"] = '"v0"'
    ctx, _, _ = ctx_factory(tofu_handler(2, apply_writes=b"new"), plan=True)
    cluster.apply_infrastructure(ctx)
    assert r2_bucket.objects == {"prod.tfstate": b"old"}


# ── Vault ─────────────────────────────────────────────────────────────────────────────


class FakeVault:
    """Initialised/sealed state machine behind `kubectl exec vault-0 -- sh -c …`."""

    OLD_KEYS = ("old-key-1-aaaaaaaa", "old-key-2-bbbbbbbb", "old-key-3-cccccccc")
    OLD_TOKEN = "old-root-token-zzzzzz"

    def __init__(self, *, initialised: bool, snapshot: bool = True) -> None:
        self.initialised = initialised
        self.sealed = True
        self.snapshot = snapshot
        self.unseals = 0
        self.keyset = "initial" if initialised else "none"
        self.restored = False
        self.events: list[str] = []
        self.init_keys = (
            "new-key-1-aaaaaaaa",
            "new-key-2-bbbbbbbb",
            "new-key-3-cccccccc",
            "new-key-4-dddddddd",
            "new-key-5-eeeeeeee",
        )
        self.init_token = "new-root-token-yyyyyy"
        self.kv: dict[str, dict[str, str]] = {}
        self.vault_init_secret = True

    def __call__(self, tool, args, stdin, env) -> Result:
        line = " ".join(args)
        if tool == "restic" and args[0] == "snapshots":
            return Result(0, '[{"id":"s"}]' if self.snapshot else "[]", "")
        if tool == "restic" and args[0] == "restore":
            target = Path(args[args.index("--target") + 1])
            (target / "d").mkdir(parents=True, exist_ok=True)
            (target / "d" / "vault-raft.snap").write_bytes(b"snapshot")
            return OK
        if tool != "kubectl":
            return OK
        if "get pod vault-0" in line:
            return Result(0, "Running", "")
        if "get secret vault-init" in line:
            if not self.vault_init_secret:
                return Result(1, "", "NotFound")
            data = {f"unseal-key-{i}": b64(k) for i, k in enumerate(self.OLD_KEYS, 1)}
            data["root-token"] = b64(self.OLD_TOKEN)
            return Result(0, json.dumps({"data": data}), "")
        if args[0] == "apply":
            self.events.append("apply-secret")
            return OK
        script = args[-1]
        if "vault status" in script:
            body = json.dumps({"initialized": self.initialised, "sealed": self.sealed})
            return Result(2 if self.sealed else 0, body, "")
        if "operator init" in script:
            self.initialised, self.sealed, self.keyset = True, True, "new"
            self.events.append("init")
            return Result(
                0,
                json.dumps(
                    {"unseal_keys_b64": list(self.init_keys), "root_token": self.init_token}
                ),
                "",
            )
        if "operator unseal" in script:
            key = (stdin or "").strip()
            expected = self.init_keys if self.keyset == "new" else self.OLD_KEYS
            if key not in expected:
                return Result(2, "", "invalid key")
            self.unseals += 1
            self.events.append(f"unseal:{self.keyset}")
            if self.unseals % 3 == 0:
                self.sealed = False
            return OK
        if "cat > /vault/data/_dr-restore.snap" in script:
            self.events.append("upload")
            return OK
        if "raft snapshot restore" in script:
            assert (stdin or "").splitlines()[0] == self.init_token  # token via stdin, first line
            self.events.append("restore")
            self.restored, self.sealed, self.keyset, self.unseals = True, True, "old", 0
            return OK
        if "secrets list" in script:
            return Result(0, "{}", "")
        if "kv get" in script:
            path = script.rsplit(" ", 1)[1]
            field = script.split("-field=")[1].split()[0]
            value = self.kv.get(path, {}).get(field)
            return Result(0, value or "", "") if value is not None else Result(2, "", "")
        if "kv patch" in script:
            self.events.append("kv-patch")
            return OK
        return OK


@pytest.fixture(autouse=True)
def _fast_vault(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction]
    monkeypatch.setattr(vault.time, "sleep", lambda _s: None)
    monkeypatch.setattr(vault, "UNSEAL_WAIT_SECONDS", 0)


def test_vault_already_up_makes_no_changes(ctx_factory) -> None:
    fake = FakeVault(initialised=True)
    fake.sealed = False
    ctx, runner, shell = ctx_factory(fake)
    creds = vault.ensure_vault(ctx)
    vault.sync_generated_secrets(ctx, creds)
    assert runner.mutating_calls() == []
    assert_no_secret_in_argv(runner, shell)


def test_vault_sealed_is_unsealed_with_the_keys_from_vault_init(ctx_factory) -> None:
    fake = FakeVault(initialised=True)
    fake.keyset = "old"
    ctx, runner, _ = ctx_factory(fake)
    vault.ensure_vault(ctx)
    assert fake.sealed is False
    assert [e for e in fake.events if e.startswith("unseal")] == ["unseal:old"] * 3
    assert_no_secret_in_argv(runner)


def test_vault_new_cluster_restores_the_snapshot_then_unseals_with_old_keys(ctx_factory) -> None:
    fake = FakeVault(initialised=False)
    ctx, runner, _ = ctx_factory(fake, answers=["y"])
    creds = vault.ensure_vault(ctx)
    assert fake.events == ["init", "unseal:new", "unseal:new", "unseal:new", "upload", "restore",
                           "unseal:old", "unseal:old", "unseal:old"]  # fmt: skip
    assert creds is not None
    assert creds.root_token == FakeVault.OLD_TOKEN
    assert fake.sealed is False
    # no key or token ever appears on a command line; they were on stdin
    for call in runner.calls:
        line = " ".join(call.args)
        for secret in (*fake.init_keys, fake.init_token, *FakeVault.OLD_KEYS, FakeVault.OLD_TOKEN):
            assert secret not in line
    assert any(s and fake.init_token in s for s in runner.seen_stdin)


def test_vault_restore_needs_confirmation(ctx_factory) -> None:
    fake = FakeVault(initialised=False)
    ctx, _, _ = ctx_factory(fake, answers=["n"])
    with pytest.raises(GuidedStepError, match="not confirmed"):
        vault.ensure_vault(ctx)
    assert "restore" not in fake.events


def test_vault_second_run_after_restore_is_a_noop(ctx_factory) -> None:
    fake = FakeVault(initialised=False)
    vault.ensure_vault(ctx_factory(fake, answers=["y"])[0])
    ctx, runner, _ = ctx_factory(fake)
    vault.ensure_vault(ctx)
    assert runner.mutating_calls() == []


def test_vault_without_snapshot_persists_new_keys_and_asks_to_seal_them(ctx_factory) -> None:
    fake = FakeVault(initialised=False, snapshot=False)
    ctx, runner, _ = ctx_factory(fake, interactive=False)
    with pytest.raises(GuidedStepError, match="not interactive"):
        vault.ensure_vault(ctx)
    assert "apply-secret" in fake.events  # the live vault-init Secret exists for the unsealer
    plain = ctx.workdir / "vault-init.secret.json"
    assert plain.stat().st_mode & 0o777 == 0o600
    assert_no_secret_in_argv(runner)
    applied = next(s for s in runner.seen_stdin if s and "vault-init" in s and "unseal-key-1" in s)
    assert fake.init_keys[0] in applied


def test_vault_regenerated_proxmox_token_is_synced_by_value_compare(ctx_factory) -> None:
    fake = FakeVault(initialised=True)
    fake.sealed = False
    ctx, runner, _ = ctx_factory(fake)
    ctx.created_api_token = True
    creds = vault.Credentials(("k",), "tok")
    vault.sync_generated_secrets(ctx, creds)
    assert "kv-patch" in fake.events
    fake.events.clear()
    fake.kv["proxmox/hp"] = {"provider_api_token": ctx.api_token.get_secret_value()}  # type: ignore[union-attr]
    vault.sync_generated_secrets(ctx, creds)
    assert fake.events == []
    assert_no_secret_in_argv(runner)


# ── app data ──────────────────────────────────────────────────────────────────────────


def backup_zip(members: dict[str, bytes]) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


Z2M_ZIP = backup_zip(
    {
        "database.db": b"{}",
        "coordinator_backup.json": b"{}",
        "state.json": b"{}",
        "configuration.yaml": b"mounted-from-git",
        "secret.yaml": b"mounted-from-sealed-secret",
        "automations.yaml": b"",
        "sub/": b"",
    }
)


def appdata_handler(
    present: bool, snapshots: bool = True, listing: str = "/zigbee2mqtt-backup.zip\n"
):
    def handler(tool, args, stdin, env) -> Result:
        if tool == "restic":
            if args[0] == "ls":
                return Result(0, listing, "")
            if args[0] == "dump":
                return Result(0, "", "", stdout_bytes=Z2M_ZIP)
            return Result(0, '[{"id":"s"}]' if snapshots else "[]", "")
        if tool == "kubectl" and "exec" in args:
            tail = " ".join(args[args.index("--") + 1 :])
            if tail.startswith(("test -f", "sh -c")):
                return OK if present else Result(1, "", "")
        return OK

    return handler


def test_zigbee2mqtt_zip_is_restored_into_the_init_container_without_git_owned_files(
    ctx_factory,
) -> None:
    import io
    import tarfile

    ctx, runner, _ = ctx_factory(appdata_handler(present=False))
    appdata.restore_app_data(ctx)

    restores = [
        (args, data)
        for tool, args, data in runner.byte_calls
        if tool == "kubectl" and "-i" in args and data
    ]
    assert len(restores) == 1
    args, data = restores[0]
    assert "wait-for-data" in args  # z2m: into the init container, before z2m starts
    assert args[args.index("--") + 1 :] == ("tar", "xf", "-", "-C", "/app/data")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
    assert {"database.db", "coordinator_backup.json", "state.json", "sub"} <= set(names)
    assert not {"configuration.yaml", "secret.yaml", "automations.yaml"} & set(names)
    assert [c for _, c in runner.piped if "mosquitto" in " ".join(c)]  # legacy tar path


def test_old_tar_snapshots_still_restore(ctx_factory) -> None:
    ctx, runner, _ = ctx_factory(appdata_handler(present=False, listing="/zigbee2mqtt-data.tar\n"))
    appdata.restore_app_data(ctx)
    assert any("wait-for-data" in " ".join(c) for _, c in runner.piped)


def test_unsafe_or_corrupt_zip_is_refused() -> None:
    with pytest.raises(BootstrapError, match="unsafe"):
        appdata.zip_to_tar(backup_zip({"../etc/passwd": b"x"}))
    with pytest.raises(BootstrapError, match="not a valid zip"):
        appdata.zip_to_tar(b"nope")


def test_app_data_is_restored_only_into_empty_volumes(ctx_factory) -> None:
    ctx, _, _ = ctx_factory(appdata_handler(present=False))
    appdata.restore_app_data(ctx)
    again, runner2, _ = ctx_factory(appdata_handler(present=True))
    appdata.restore_app_data(again)
    assert runner2.piped == []
    assert not [d for _, _, d in runner2.byte_calls if d]


def test_app_data_skips_apps_without_a_snapshot(ctx_factory) -> None:
    ctx, runner, _ = ctx_factory(appdata_handler(present=False, snapshots=False))
    appdata.restore_app_data(ctx)
    assert runner.piped == []


# ── live machine-config comparison ────────────────────────────────────────────────────


def machine_config_plan(*nodes: tuple[str, str | None]) -> dict:
    return {
        "resource_changes": [
            {
                "address": f"apply.this[node-{ip[-1]}]",
                "type": "talos_machine_configuration_apply",
                "change": {
                    "actions": ["update"],
                    "before": {},
                    "after": {"node": ip, "machine_configuration_input": config},
                },
            }
            for ip, config in nodes
        ]
    }


def live_diff_handler(outputs: dict[str, Result], *, talosconfig: Result | None = None):
    talosconfig = talosconfig or Result(0, "tc", "")

    def handler(tool, args, stdin, env) -> Result:
        if tool == "tofu" and args[0] == "output":
            return talosconfig
        if tool == "talosctl":
            node = args[args.index("--nodes") + 1]
            assert "apply-config" in args
            assert "--dry-run" in args  # never a real apply
            return outputs[node]
        return OK

    return handler


def test_live_diff_reports_identical_and_differing_nodes(ctx_factory, tmp_path, caplog) -> None:
    import logging

    diff = (
        "--- a\n+++ b\n@@ -1,3 +1,4 @@\n+    kind: KubeAuthenticationConfig\n"
        "+    token: SECRETTOKEN\n-    old: line\n"
        "Dry run summary:\nNode x: Applied configuration without a reboot (dry-run)\n"
    )
    outputs = {"10.0.0.1": Result(0, diff, ""), "10.0.0.2": Result(0, "no changes\n", "")}
    ctx, runner, _ = ctx_factory(live_diff_handler(outputs))
    session = cluster.TofuSession(tmp_path / "w", {}, tmp_path / "s")
    session.workdir.mkdir()
    plan = machine_config_plan(("10.0.0.1", "cfg-1"), ("10.0.0.2", "cfg-2"))
    with caplog.at_level(logging.INFO, logger="homelab_bootstrap"):
        cluster.diff_live_machine_configs(ctx, session, plan)
    text = caplog.text
    assert "apply.this[node-1]: differs from the live config" in text
    assert "KubeAuthenticationConfig" in text
    assert "SECRETTOKEN" not in text
    assert "token: (hidden)" in text
    assert "apply.this[node-2]: identical to the live config" in text
    assert "talosctl: Node x: Applied configuration without a reboot (dry-run)" in text
    assert runner.mutating_calls() == []
    config_file = session.workdir / "live-config" / "10.0.0.1.yaml"
    assert config_file.read_text() == "cfg-1"
    assert oct(config_file.stat().st_mode & 0o777) == "0o600"


def test_live_diff_is_skipped_without_talosconfig_or_talosctl(ctx_factory, tmp_path) -> None:
    ctx, runner, _ = ctx_factory(live_diff_handler({}, talosconfig=Result(1, "", "no such output")))
    session = cluster.TofuSession(tmp_path / "w", {}, tmp_path / "s")
    session.workdir.mkdir()
    cluster.diff_live_machine_configs(ctx, session, machine_config_plan(("10.0.0.1", "c")))
    assert not any(call.tool == "talosctl" for call in runner.calls)

    runner.which = lambda tool: None if tool == "talosctl" else f"/fake/{tool}"
    cluster.diff_live_machine_configs(ctx, session, machine_config_plan(("10.0.0.1", "c")))
    assert not any(call.tool == "talosctl" for call in runner.calls)


def test_live_diff_failure_is_not_fatal(ctx_factory, tmp_path, caplog) -> None:
    import logging

    outputs = {
        "10.0.0.1": Result(1, "", "rpc error:\n\t* UnattendedInstallConfig conflicts " + "x" * 300)
    }
    ctx, _, _ = ctx_factory(live_diff_handler(outputs))
    session = cluster.TofuSession(tmp_path / "w", {}, tmp_path / "s")
    session.workdir.mkdir()
    with caplog.at_level(logging.INFO, logger="homelab_bootstrap"):
        cluster.diff_live_machine_configs(ctx, session, machine_config_plan(("10.0.0.1", "c")))
    assert "could not compare: rpc error: * UnattendedInstallConfig conflicts" in caplog.text
    assert "x" * 300 in caplog.text  # not cut short: the reason is the point


def test_live_diff_says_when_the_config_is_only_known_after_apply(
    ctx_factory, tmp_path, caplog
) -> None:
    import logging

    ctx, runner, _ = ctx_factory(live_diff_handler({}))
    session = cluster.TofuSession(tmp_path / "w", {}, tmp_path / "s")
    session.workdir.mkdir()
    plan = machine_config_plan(("10.0.0.1", None), ("10.0.0.2", None))
    with caplog.at_level(logging.INFO, logger="homelab_bootstrap"):
        cluster.diff_live_machine_configs(ctx, session, plan)
    assert "SKIPPED for 2 node(s)" in caplog.text
    assert "known after apply" in caplog.text
    assert not any(call.tool == "talosctl" for call in runner.calls)
