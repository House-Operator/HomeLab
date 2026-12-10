"""OpenTofu apply and the minimal platform bootstrap (Cilium, Argo CD, repo access, root app).

Everything observes first: `tofu plan -detailed-exitcode` decides whether to apply, `helm list`
whether to install, `kubectl diff`/hash compares whether to apply a manifest.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from homelab_bootstrap import r2, tofu_plan
from homelab_bootstrap.console import log
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.proc import Result
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.repo import chart_of, gateway_crds, gateway_version
from homelab_bootstrap.state import write_atomic
from homelab_bootstrap.state_store import StateStore

TOFU_DIR = "tofu/clusters/prod"
RUNNER_STATE = "/opt/homelab/state/prod.tfstate"
CILIUM_APP = "k8s/infra/network/cilium/application.yaml"
ARGOCD_APP = "k8s/infra/controllers/argocd/application.yaml"
API_WAIT_SECONDS = 300
MAX_DIFF_LINES = 60
OUTCOME_WORDS = ("reboot", "applied configuration", "dry run")
MAX_ERROR_CHARS = 800
READ_ONLY_TOKEN = "unused-only-outputs-are-read"  # noqa: S105 - required variable; no provider call is made
PLAN_FILE = "tfplan"  # inside the private tofu copy, which is shredded when the session ends


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


# ── OpenTofu ──────────────────────────────────────────────────────────────────────────


def prepare_tofu(ctx: Context) -> Path:
    """A private copy of tofu/ so `tofu init` never dirties the checkout."""
    destination = ctx.workdir / "tofu"
    shutil.copytree(
        ctx.repo / "tofu",
        destination,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(".terraform", "*.tfstate*", ".terraform.lock.hcl.bak"),
    )
    return destination / "clusters" / "prod"


def tofu_env(ctx: Context, *, read_only: bool = False) -> dict[str, str]:
    """The tofu environment. `read_only` (only outputs are read) needs no Proxmox credentials."""
    if read_only:
        return {
            "TF_VAR_proxmox_api_token": READ_ONLY_TOKEN,
            "TF_VAR_tf_state_passphrase": ctx.inputs.tofu.state_passphrase.get_secret_value(),
            "TF_IN_AUTOMATION": "1",
        }
    if ctx.api_token is None:
        raise ConfigurationError(
            "no Proxmox API token: add 'proxmox.api_token' to the input file, or run the "
            "'proxmox' phase first so the tool can create one"
        )
    env = {
        "TF_VAR_proxmox_api_token": ctx.api_token.get_secret_value(),
        "TF_VAR_tf_state_passphrase": ctx.inputs.tofu.state_passphrase.get_secret_value(),
        "TF_VAR_proxmox_ssh_username": ctx.inputs.proxmox.ssh_user,
        "TF_IN_AUTOMATION": "1",
    }
    if ctx.agent_socket is not None:
        env["SSH_AUTH_SOCK"] = str(ctx.agent_socket)
    return env


@dataclass
class TofuSession:
    workdir: Path
    env: dict[str, str]
    state: Path


def open_tofu(
    ctx: Context, store: StateStore | None = None, *, read_only: bool = False
) -> TofuSession:
    """Pull the state from R2 (the source of truth), copy the tree and `tofu init`."""
    run = ctx.runner
    state_dir = ctx.workdir / "state"
    state = state_dir / r2.STATE_OBJECT
    (store or ctx.store or r2.state_store(ctx.inputs, r2.state_owner())).pull(state_dir)
    if not state.is_file():
        log.info("no tofu state in R2: this is a first-ever install")
    workdir = prepare_tofu(ctx)
    env = tofu_env(ctx, read_only=read_only)
    run.run(
        "tofu", "init", "-input=false", "-no-color", f"-backend-config=path={state}",
        cwd=workdir, env=env,
    )  # fmt: skip
    return TofuSession(workdir, env, state)


def fetch_kubeconfig(ctx: Context, session: TofuSession) -> None:
    out = ctx.runner.run(
        "tofu", "output", "-raw", "kubeconfig", cwd=session.workdir, env=session.env, check=False
    )
    if out.ok and out.stdout.strip():
        REDACTOR.register(out.stdout)
        path = ctx.workdir / "kubeconfig"
        write_atomic(path, out.stdout, 0o600)
        ctx.kubeconfig = path


def require_kubeconfig(ctx: Context) -> None:
    if ctx.kubeconfig is None:
        fetch_kubeconfig(ctx, open_tofu(ctx))
    if ctx.kubeconfig is None:
        raise ConfigurationError("no kubeconfig in the tofu state: has the cluster been created?")


def read_plan(ctx: Context, session: TofuSession) -> dict[str, Any] | None:
    shown = ctx.runner.run(
        "tofu", "show", "-json", "-no-color", PLAN_FILE,
        cwd=session.workdir, env=session.env, check=False,
    )  # fmt: skip
    try:
        return tofu_plan.parse(shown.stdout) if shown.ok else None
    except ValueError:
        return None


def log_plan_changes(plan: dict[str, Any] | None) -> None:
    """Show what the saved plan will do (informational, never fatal)."""
    try:
        lines = tofu_plan.summarize(plan) if plan is not None else []
    except (KeyError, TypeError):
        lines = []
    if not lines:
        log.info("  (could not read the plan details; run `tofu plan` in the workdir)")
    for line in lines:
        log.info("  %s", line)


def compare_with_live(ctx: Context, client: Path, candidate: Path, target: Any) -> None:
    """Dry-run one node's new config against the live node and print what differs."""
    result = ctx.runner.run(
        "talosctl", "--talosconfig", str(client), "--nodes", target.node,
        "--endpoints", target.node, "apply-config", "--dry-run", "--mode", "auto",
        "--file", str(candidate), check=False, timeout=60,
    )  # fmt: skip
    if not result.ok:
        reason = " ".join((result.stderr or result.stdout).split())  # one line, full text
        log.info("  %s: could not compare: %s", target.address, reason[:MAX_ERROR_CHARS])
        return
    lines = [ln for ln in (result.stdout + result.stderr).splitlines() if ln.strip()]
    diff = [
        ln for ln in lines if ln.startswith(("+", "-", "@@")) and not ln.startswith(("+++", "---"))
    ]
    if not diff:
        log.info("  %s: identical to the live config", target.address)
    else:
        log.info("  %s: differs from the live config:", target.address)
        for ln in diff[:MAX_DIFF_LINES]:
            log.info("      %s", tofu_plan.shorten(tofu_plan.mask_diff_line(ln)))
        if len(diff) > MAX_DIFF_LINES:
            log.info("      … %d more lines", len(diff) - MAX_DIFF_LINES)
    # What Talos says it would do (e.g. "Applied configuration without a reboot"): the line
    # that matters before an apply, and not part of the diff itself.
    for ln in [ln.strip() for ln in lines if any(w in ln.lower() for w in OUTCOME_WORDS)][:3]:
        log.info("      talosctl: %s", tofu_plan.shorten(ln))


def diff_live_machine_configs(ctx: Context, session: TofuSession, plan: dict[str, Any]) -> None:
    """For each node the plan re-applies, show how its new machine config differs from the
    live one (`talosctl apply-config --dry-run`). Read-only; skipped when it can't be done."""
    run = ctx.runner
    try:
        targets = tofu_plan.machine_config_targets(plan)
        unresolved = tofu_plan.unresolved_machine_configs(plan)
    except (KeyError, TypeError):
        targets, unresolved = [], []
    if unresolved:
        log.info(
            "  live machine-config comparison SKIPPED for %d node(s): the new config is only known "
            "after apply (talos_version or the machine secrets changed), so its diff against the "
            "live config cannot be shown. Review the change by hand before applying.",
            len(unresolved),
        )
    if not targets:
        return
    if run.which("talosctl") is None:
        log.info("  (talosctl not found: skipping the live machine-config comparison)")
        return
    talosconfig = run.run(
        "tofu", "output", "-raw", "talosconfig", cwd=session.workdir, env=session.env, check=False
    )
    if not talosconfig.ok or not talosconfig.stdout.strip():
        log.info("  (no talosconfig in the tofu state yet: nothing live to compare with)")
        return
    private = session.workdir / "live-config"
    private.mkdir(mode=0o700, exist_ok=True)
    client = private / "talosconfig"
    write_atomic(client, talosconfig.stdout, 0o600)
    log.info("live machine-config comparison (talosctl apply-config --dry-run):")
    for target in targets:
        candidate = private / f"{target.node}.yaml"
        write_atomic(candidate, target.config, 0o600)
        compare_with_live(ctx, client, candidate, target)


def apply_infrastructure(ctx: Context) -> None:
    """Plan and apply under the R2 state lock; the state always goes back to R2 afterwards."""
    store = ctx.store or r2.state_store(ctx.inputs, r2.state_owner())
    plan_only = ctx.runner.plan_only
    if plan_only:
        log.info("plan: would take the R2 lock")
    else:
        store.lock()
    try:
        session = open_tofu(ctx, store)
        try:
            _plan_and_apply(ctx, session)
        finally:
            # Also after a failed or partial apply: tofu writes state as it goes, and a state
            # that is not saved would orphan whatever it already created.
            if not plan_only:
                store.push(session.state.parent)
        fetch_kubeconfig(ctx, session)
        mirror_state_to_runner(ctx, session.state)
    finally:
        if not plan_only:
            store.unlock()


def _plan_and_apply(ctx: Context, session: TofuSession) -> None:
    run = ctx.runner
    plan = run.run(
        "tofu", "plan", "-input=false", "-no-color", "-detailed-exitcode", "-lock-timeout=60s",
        f"-out={PLAN_FILE}", cwd=session.workdir, env=session.env, check=False,
    )  # fmt: skip
    if plan.returncode == 0:
        log.info("ok: infrastructure matches the configuration")
    elif plan.returncode == 2:  # noqa: PLR2004 - tofu: 2 = changes pending
        summary = [ln for ln in plan.stdout.splitlines() if ln.startswith("Plan:")]
        log.info("infrastructure changes pending: %s", summary[0] if summary else "see plan")
        plan_json = read_plan(ctx, session)
        log_plan_changes(plan_json)
        if plan_json is not None:
            diff_live_machine_configs(ctx, session, plan_json)
        run.run(
            "tofu", "apply", "-input=false", "-no-color", "-auto-approve", "-lock-timeout=60s",
            cwd=session.workdir, env=session.env, mutating=True,
        )  # fmt: skip
    else:
        raise BootstrapError(f"tofu plan failed (exit {plan.returncode})")


def mirror_state_to_runner(ctx: Context, state: Path) -> None:
    """Keep the runner LXC's copy (`/opt/homelab/state`) in step; CI itself reads only R2."""
    after = _sha(state)
    if after is None:
        return
    vmid = str(ctx.inputs.runner.vmid)
    probe = ctx.shell.run(
        f"pct exec {vmid} -- sha256sum {RUNNER_STATE}", check=False, mutating=False
    )
    if probe.ok and probe.stdout.split()[:1] == [after]:
        return
    ctx.shell.run(
        f"pct exec {vmid} -- sh -c 'cat > {RUNNER_STATE}.new && chmod 600 {RUNNER_STATE}.new "
        f"&& mv {RUNNER_STATE}.new {RUNNER_STATE}'",
        input_bytes=state.read_bytes(),
        mutating=True,
    )


# ── Platform ──────────────────────────────────────────────────────────────────────────


def kube_env(ctx: Context) -> dict[str, str]:
    if ctx.kubeconfig is None or not ctx.kubeconfig.is_file():
        raise ConfigurationError("no kubeconfig yet: run the 'infrastructure' phase first")
    return {"KUBECONFIG": str(ctx.kubeconfig)}


def kubectl(
    ctx: Context,
    *args: str,
    input_text: str | None = None,
    input_bytes: bytes | None = None,
    check: bool = True,
    mutating: bool = False,
    timeout: float = 900,
) -> Result:
    return ctx.runner.run(
        "kubectl", *args, env=kube_env(ctx), input_text=input_text, input_bytes=input_bytes,
        check=check, mutating=mutating, timeout=timeout,
    )  # fmt: skip


def wait_for_api(ctx: Context) -> None:
    deadline = time.monotonic() + API_WAIT_SECONDS
    while True:
        if kubectl(ctx, "get", "--raw", "/readyz", check=False).ok:
            return
        if time.monotonic() > deadline:
            raise BootstrapError("the Kubernetes API did not become ready")
        time.sleep(5)


def ensure_gateway_crds(ctx: Context) -> None:
    manifest = gateway_crds(ctx.repo)
    wanted = gateway_version(manifest)
    out = kubectl(
        ctx, "get", "crd", "gateways.gateway.networking.k8s.io",
        "-o", r"jsonpath={.metadata.annotations.gateway\.networking\.k8s\.io/bundle-version}",
        check=False,
    )  # fmt: skip
    if out.ok and out.stdout.strip() == wanted:
        log.info("ok: Gateway API CRDs %s", wanted)
        return
    kubectl(ctx, "apply", "--server-side", "-f", str(manifest), mutating=True)


def _helm_current(ctx: Context, release: str, namespace: str) -> str | None:
    out = ctx.runner.run(
        "helm", "list", "-n", namespace, "--filter", f"^{release}$", "-o", "json",
        env=kube_env(ctx), check=False,
    )  # fmt: skip
    if not out.ok:
        return None
    for item in cast(list[dict[str, object]], json.loads(out.stdout or "[]")):
        if item.get("name") == release and item.get("status") == "deployed":
            return str(item.get("chart"))
    return None


def _managed_by_argocd(ctx: Context, release: str) -> bool:
    """True once Argo CD has an Application named like the release: it owns the objects then."""
    found = kubectl(
        ctx, "-n", "argocd", "get", "applications.argoproj.io", release, "-o", "name", check=False
    )
    return found.ok and bool(found.stdout.strip())


def _helm_install(
    ctx: Context, release: str, namespace: str, *, app: str, values: str, extra: list[str]
) -> bool:
    """Install the chart with helm only for the cold start; afterwards Argo CD owns it.

    Argo CD syncs these same charts (and Renovate bumps their versions there), so its objects
    carry Argo's tracking, not Helm's ownership annotations, and `helm upgrade` fails on them
    ("exists and cannot be imported into the current release") or would fight Argo.
    """
    chart = chart_of(ctx.repo / app)
    if _helm_current(ctx, release, namespace) == f"{chart.name}-{chart.version}":
        log.info("ok: %s %s", release, chart.version)
        return False
    if _managed_by_argocd(ctx, release):
        log.info(
            "ok: %s is managed by Argo CD (its Application exists); helm leaves it alone", release
        )
        return False
    env = kube_env(ctx)
    ctx.runner.run("helm", "repo", "add", chart.name, chart.repo_url, "--force-update", env=env)
    ctx.runner.run(
        "helm", "upgrade", "--install", release, f"{chart.name}/{chart.name}",
        "--version", chart.version, "--namespace", namespace, "--create-namespace",
        "-f", str(ctx.repo / values), *extra,
        env=env, mutating=True, timeout=900,
    )  # fmt: skip
    return True


def ensure_cilium(ctx: Context) -> None:
    changed = _helm_install(
        ctx, "cilium", "kube-system",
        app=CILIUM_APP, values="k8s/infra/network/cilium/values.yaml",
        extra=[
            # their CRDs (kube-prometheus-stack) are not installed yet; Argo re-enables them
            "--set", "prometheus.serviceMonitor.enabled=false",
            "--set", "operator.prometheus.serviceMonitor.enabled=false",
            "--set", "hubble.metrics.serviceMonitor.enabled=false",
        ],
    )  # fmt: skip
    if ctx.plan_only:
        return
    kubectl(ctx, "wait", "--for=condition=Ready", "nodes", "--all", "--timeout=5m", timeout=400)
    if changed:  # the operator cannot schedule until the agent provides the CNI
        kubectl(
            ctx, "-n", "kube-system", "rollout", "restart", "deploy/cilium-operator", mutating=True
        )
        kubectl(
            ctx, "-n", "kube-system", "rollout", "status", "deploy/cilium-operator", "--timeout=3m"
        )


def ensure_argocd(ctx: Context) -> None:
    _helm_install(
        ctx, "argocd", "argocd",
        app=ARGOCD_APP, values="k8s/infra/controllers/argocd/values.yaml",
        extra=["--wait", "--timeout", "6m"],
    )  # fmt: skip


def live_secret(ctx: Context, namespace: str, name: str) -> dict[str, str] | None:
    out = kubectl(ctx, "-n", namespace, "get", "secret", name, "-o", "json", check=False)
    if not out.ok:
        return None
    data = cast(dict[str, str], json.loads(out.stdout).get("data") or {})
    return {k: base64.b64decode(v).decode(errors="replace") for k, v in data.items()}


def ensure_repo_secret(ctx: Context) -> None:
    gh = ctx.inputs.github
    wanted = {
        "type": "git",
        "url": f"https://github.com/{gh.org}/{gh.repo}.git",
        "githubAppID": gh.app.app_id,
        "githubAppInstallationID": gh.app.installation_id,
        "githubAppPrivateKey": gh.app.private_key.get_secret_value(),
    }
    live = live_secret(ctx, "argocd", "repo-homelab")
    if live is not None and all(live.get(k, "").strip() == v.strip() for k, v in wanted.items()):
        log.info("ok: Argo CD repository credentials")
        return
    manifest = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "repo-homelab",
            "namespace": "argocd",
            "labels": {"argocd.argoproj.io/secret-type": "repository"},
        },
        "type": "Opaque",
        "stringData": wanted,
    }
    kubectl(ctx, "apply", "-f", "-", input_text=json.dumps(manifest), mutating=True)


def ensure_sealed_secrets_key(ctx: Context) -> None:
    """Restore the controller's key from restic BEFORE Argo syncs the controller."""
    run, inputs = ctx.runner, ctx.inputs
    if not r2.has_snapshot(run, inputs, r2.REPO_CLUSTER, "sealed-secrets-key"):
        log.warning(
            "No sealed-secrets key in R2 (restic-cluster): committed SealedSecrets "
            "will NOT decrypt unless the controller already holds the old key."
        )
        if not ctx.guide.confirm("Continue without restoring the sealed-secrets key?"):
            raise BootstrapError("aborted: no sealed-secrets key available")
        return
    target = ctx.workdir / "restore-sealed-key"
    key = r2.restore_latest(
        run, inputs, r2.REPO_CLUSTER, "sealed-secrets-key",
        target=target, include="sealed-secrets-key.yaml",
    )  # fmt: skip
    try:
        kubectl(ctx, "get", "namespace", "kube-system")
        in_sync = kubectl(ctx, "diff", "-f", str(key), check=False).returncode == 0
        if in_sync:
            log.info("ok: sealed-secrets key already present")
        else:
            kubectl(ctx, "apply", "-f", str(key), mutating=True)
    finally:
        shutil.rmtree(target, ignore_errors=True)


def ensure_root_app(ctx: Context) -> None:
    for manifest in ("k8s/clusters/prod/project.yaml", "k8s/clusters/prod/root.yaml"):
        path = str(ctx.repo / manifest)
        if kubectl(ctx, "diff", "-f", path, check=False).returncode == 0:
            log.info("ok: %s", manifest)
        else:
            kubectl(ctx, "apply", "-f", path, mutating=True)


def bootstrap_platform(ctx: Context) -> None:
    wait_for_api(ctx)
    ensure_gateway_crds(ctx)
    ensure_cilium(ctx)
    ensure_argocd(ctx)
    ensure_repo_secret(ctx)
    ensure_sealed_secrets_key(ctx)
    ensure_root_app(ctx)
