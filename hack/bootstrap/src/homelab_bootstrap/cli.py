"""house-operator: cold-start the HomeLab from an encrypted input file.

house-operator secrets init OUT.gpg     build + encrypt the input file interactively
house-operator secrets validate IN.gpg  decrypt, validate (no network), exit
house-operator run IN.gpg [--plan] [--phase NAME ...] [--allow-destructive NAME ...]
house-operator kubeconfig IN.gpg [--output ~/.kube/homelab-prod.yaml]
    read the admin kubeconfig from the tofu state in R2 (under the HomeLab lock), save it 0600 and
    tell you how to point KUBECONFIG at it
house-operator completion bash|zsh|fish
    print the code that enables tab completion:  eval "$(house-operator completion zsh)"
house-operator cluster-upgrade --talosconfig F --kubeconfig F --tfvars F [--plan]
    roll Talos and Kubernetes to the versions in the cluster tfvars (nodes are discovered live)
house-operator state pull DIR | lock | push DIR | unlock
    the OpenTofu state in R2 with locking (used by the tofu-plan / tofu-apply workflows; the
    credentials come from R2_S3_API, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY)
"""

from __future__ import annotations

import argparse
import io
import os
import resource
import sys
from collections.abc import Generator, Sequence
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import cast

import argcomplete
from argcomplete.shell_integration import shellcode
from ruamel.yaml import YAML

from homelab_bootstrap import cluster_upgrade, gpg, inputs, phases, prereqs, r2, ssh
from homelab_bootstrap.checkout import ensure_latest_main
from homelab_bootstrap.completion import (
    DIRECTORIES,
    GPG_FILES,
    TFVARS_FILES,
    YAML_FILES,
    complete_with,
)
from homelab_bootstrap.console import (
    ask,
    ask_hidden,
    configure_logging,
    is_interactive,
    log,
    show,
)
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.github import GitHubClient
from homelab_bootstrap.guided import Guide
from homelab_bootstrap.inputs import Inputs
from homelab_bootstrap.kubeconfig import (
    DEFAULT_DESTINATION,
    ENV_NAME,
    Destination,
    KubeconfigExporter,
    usage_hint,
)
from homelab_bootstrap.proc import Result, Runner
from homelab_bootstrap.redact import REDACTOR, scrub
from homelab_bootstrap.state import (
    DEFAULT_WORKDIR,
    Progress,
    ensure_workdir,
    locked,
    shred_dir,
)
from homelab_bootstrap.state_store import (
    S3Bucket,
    StateStore,
    make_client,
    state_owner_from_env,
)

# Environment variables handed to children; everything else (cloud creds, SSH_AUTH_SOCK,
# KUBECONFIG, VAULT_*, AWS_*, GITHUB_TOKEN …) is dropped so nothing leaks by inheritance.
ENV_ALLOWLIST = (
    "PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR", "USER", "LOGNAME", "SHELL",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
)  # fmt: skip
DESTRUCTIVE = ("proxmox-token",)
COMMAND = "house-operator"


class NoShell:
    """Stands in for the Proxmox channel when only cluster phases run."""

    def run(self, command: str, **_: object) -> Result:
        raise BootstrapError(
            f"this phase needs SSH to Proxmox (tried: {command.split(maxsplit=1)[0]})"
        )

    def sh(self, *argv: str, **_: object) -> Result:
        raise BootstrapError(f"this phase needs SSH to Proxmox (tried: {argv[0]})")


def clean_environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k in ENV_ALLOWLIST}


def harden_process() -> None:
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # no core dumps with secrets in them


def read_inputs(path: Path, runner: Runner) -> Inputs:
    if not is_interactive():
        raise ConfigurationError("the GPG passphrase is read from the terminal; run interactively")
    passphrase = ask_hidden("Passphrase for the input file: ")
    REDACTOR.register(passphrase)
    return inputs.parse(gpg.decrypt(runner, path, passphrase))


def find_repo(explicit: Path | None) -> Path:
    candidate = (explicit or Path(__file__).resolve().parents[4]).resolve()
    if not (candidate / "tofu/clusters/prod").is_dir():
        raise ConfigurationError(f"{candidate} is not a HomeLab checkout; pass --repo")
    return candidate


@contextmanager
def session(
    args: argparse.Namespace, *, offline: bool = False
) -> Generator[tuple[Context, phases.Pipeline]]:
    """Everything a run needs. `offline`: no SSH to Proxmox (the command only talks to R2/tofu)."""
    runner = Runner(clean_environment(), plan_only=args.plan)
    guide = Guide(interactive=is_interactive(), plan_only=args.plan)
    prereqs.ensure(runner, guide)  # before the passphrase prompt: gpg itself may be missing
    repo = find_repo(Path(args.repo) if args.repo else None)
    # Before the passphrase prompt: a stale checkout must not cost a typed secret.
    ensure_latest_main(runner, guide, repo)
    parsed = read_inputs(Path(args.input), runner)
    REDACTOR.register(*parsed.secret_values())
    workdir = ensure_workdir(Path(args.workdir))
    names = phases.select(args.phase or [])
    # One R2 lock for the whole run (not only `infrastructure`): a nightly backup or a
    # cluster-upgrade must not overlap it. Waits for them; plan mode changes nothing, takes none.
    store = None if args.plan else r2.state_store(parsed, r2.state_owner())
    with locked(workdir), store.hold() if store else nullcontext():
        try:
            if offline or set(names) <= phases.OFFLINE_PHASES:
                ctx = Context(parsed, runner, NoShell(), guide, workdir, repo, store=store)  # pyright: ignore[reportArgumentType]
                yield ctx, phases.Pipeline(ctx, GitHubClient(runner, parsed.github))
            else:
                with ssh.connect(runner, parsed.proxmox, workdir) as remote:
                    ctx = Context(
                        parsed, runner, remote, guide, workdir, repo,
                        allow_destructive=frozenset(args.allow_destructive or []),
                        store=store,
                        agent_socket=remote.agent_socket,
                    )  # fmt: skip
                    yield ctx, phases.Pipeline(ctx, GitHubClient(runner, parsed.github))
        finally:
            shred_dir(workdir / "tofu")
            for leftover in ("kubeconfig", "agent.sock", "known_hosts"):
                (workdir / leftover).unlink(missing_ok=True)
            for directory in ("restore-sealed-key", "restore-vault"):
                shred_dir(workdir / directory)


def cmd_run(args: argparse.Namespace) -> int:
    with session(args) as (ctx, pipeline):
        progress = Progress(ctx.workdir)
        for name in phases.select(args.phase or []):
            progress.mark(name, "started")
        phases.run(pipeline, args.phase or [])
        for name in phases.select(args.phase or []):
            progress.mark(name, "plan" if args.plan else "done")
    log.info("\nnothing was changed (plan mode)" if args.plan else "\ndone")
    return 0


def cmd_kubeconfig(args: argparse.Namespace) -> int:
    """Save the cluster's admin kubeconfig from the R2 state and say how to use it."""
    destination = Destination(Path(args.output))
    destination.check()  # before the passphrase prompt: a bad target must not cost a typed secret
    with session(args, offline=True) as (ctx, _pipeline):  # holds the R2 lock while reading
        try:
            path = KubeconfigExporter(ctx, destination).export()
        finally:
            shred_dir(ctx.workdir / "state")
    show(usage_hint(path, os.environ.get(ENV_NAME)))
    return 0


SHELLS = ("bash", "zsh", "fish")


def cmd_completion(args: argparse.Namespace) -> int:
    """Print the line that turns on tab completion for this shell (see `completion --help`)."""
    sys.stdout.write(shellcode([COMMAND], shell=args.shell))
    return 0


def cmd_state(args: argparse.Namespace) -> int:
    """Pull / lock / push / unlock the R2 state; credentials come from the environment."""
    values: dict[str, str] = {}
    for name in ("R2_S3_API", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        value = os.environ.get(name, "")
        if not value:
            raise ConfigurationError(f"{name} is not set")
        values[name] = value
    REDACTOR.register(values["R2_ACCESS_KEY_ID"], values["R2_SECRET_ACCESS_KEY"])
    store = StateStore(
        S3Bucket(
            make_client(
                values["R2_S3_API"], values["R2_ACCESS_KEY_ID"], values["R2_SECRET_ACCESS_KEY"]
            ),
            values["R2_BUCKET"],
        ),
        state_owner_from_env(),
    )
    match args.action:
        case "pull":
            store.pull(Path(args.directory))
        case "push":
            store.push(Path(args.directory))
        case "lock":
            store.lock()
        case _:
            store.unlock()
    return 0


def cmd_cluster_upgrade(args: argparse.Namespace) -> int:
    runner = Runner(clean_environment(), plan_only=args.plan)
    cluster_upgrade.run(
        runner,
        talosconfig=Path(args.talosconfig),
        kubeconfig=Path(args.kubeconfig),
        tfvars=Path(args.tfvars),
        kubernetes=not args.skip_kubernetes,
    )
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    runner = Runner(clean_environment())
    prereqs.ensure(runner, Guide(interactive=is_interactive()))
    parsed = read_inputs(Path(args.input), runner)
    REDACTOR.register(*parsed.secret_values())
    log.info("input file is valid")
    return 0


FIELDS: tuple[tuple[str, str, bool, str], ...] = (
    ("r2.s3_api", "R2 S3 API endpoint (https://<account>.r2.cloudflarestorage.com)", False, ""),
    ("r2.bucket", "R2 bucket", False, ""),
    ("r2.access_key_id", "R2 access key id", True, ""),
    ("r2.secret_access_key", "R2 secret access key", True, ""),
    ("restic.password", "restic repository password", True, ""),
    ("tofu.state_passphrase", "OpenTofu state passphrase (>=16 chars)", True, ""),
    ("proxmox.host", "Proxmox host (IP or name)", False, ""),
    ("proxmox.ssh_private_key", "path to the SSH private key for root@proxmox", False, ""),
    ("proxmox.ssh_host_fingerprint", "Proxmox SSH host key fingerprint (SHA256:...)", False, ""),
    ("github.app.app_id", "GitHub App id", False, ""),
    ("github.app.installation_id", "GitHub App installation id", False, ""),
    ("github.app.private_key", "path to the GitHub App private key (PEM)", False, ""),
    ("runner.vmid", "gh-runner LXC VMID", False, ""),
    ("runner.template", "LXC template (storage:vztmpl/<file>)", False, ""),
)  # fmt: skip
PATH_FIELDS = frozenset({"proxmox.ssh_private_key", "github.app.private_key"})
INTEGER_FIELDS = frozenset({"runner.vmid"})


def nest(flat: dict[str, object]) -> dict[str, object]:
    """{'a.b': 1} -> {'a': {'b': 1}}"""
    document: dict[str, object] = {}
    for dotted, value in flat.items():
        *parents, leaf = dotted.split(".")
        node = document
        for key in parents:
            child = node.setdefault(key, {})
            node = cast(dict[str, object], child)
        node[leaf] = value
    return document


def ask_nics() -> list[dict[str, object]]:
    """The runner's interfaces: VLAN tag (blank = untagged), `dhcp` or a CIDR, optional gateway."""
    count = int(ask("gh-runner network interfaces [1]: ") or "1")
    nics: list[dict[str, object]] = []
    for index in range(count):
        vlan = ask(f"  eth{index} VLAN tag (blank = untagged): ")
        address = (
            ask(f"  eth{index} address: 'dhcp' or CIDR (e.g. 10.10.6.30/24) [dhcp]: ") or "dhcp"
        )
        nic: dict[str, object] = {"ip": address}
        if vlan:
            nic["vlan"] = int(vlan)
        if address != "dhcp":
            gateway = ask(f"  eth{index} gateway (blank = none): ")
            if gateway:
                nic["gateway"] = gateway
        if ask(f"  eth{index} Proxmox firewall on? [y/N]: ").lower() in {"y", "yes"}:
            nic["firewall"] = True
        nics.append(nic)
    return nics


def build_document() -> str:
    """Interactively collect the fields and render YAML (in memory only)."""
    flat: dict[str, object] = {}
    for dotted, prompt, hidden, default in FIELDS:
        suffix = f" [{default}]" if default else ""
        raw = ask_hidden(f"{prompt}{suffix}: ") if hidden else ask(f"{prompt}{suffix}: ")
        value: object = raw.strip() or default
        if dotted in PATH_FIELDS:
            value = Path(str(value)).expanduser().read_text()
        elif dotted in INTEGER_FIELDS:
            value = int(str(value))
        if isinstance(value, str) and hidden:
            REDACTOR.register(value)
        flat[dotted] = value
    flat["runner.nics"] = ask_nics()
    buffer = io.StringIO()
    YAML().dump(nest(flat), buffer)  # pyright: ignore[reportUnknownMemberType]
    return buffer.getvalue()


def cmd_init(args: argparse.Namespace) -> int:
    if not is_interactive():
        raise ConfigurationError("`secrets init` needs a terminal")
    out = Path(args.output)
    if out.exists():
        raise ConfigurationError(f"{out} already exists; refusing to overwrite")
    runner = Runner(clean_environment())
    text = build_document()
    inputs.parse(text)  # validate before encrypting; errors never echo values
    first, second = ask_hidden("Choose a passphrase for the file: "), ask_hidden("Repeat it: ")
    if first != second or len(first) < inputs.MIN_PASSPHRASE:
        raise ConfigurationError("passphrases differ or are shorter than 16 characters")
    REDACTOR.register(first)
    gpg.encrypt(runner, text, out, first)
    log.info("wrote %s (encrypted). Keep an offline backup; there is no plaintext copy.", out)
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog=COMMAND,
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    root.add_argument("-v", "--verbose", action="store_true")
    commands = root.add_subparsers(dest="command", required=True)

    secrets = commands.add_parser("secrets", help="create or check the encrypted input file")
    secrets_sub = secrets.add_subparsers(dest="action", required=True)
    init = secrets_sub.add_parser("init", help="interactively build and encrypt the input file")
    complete_with(init.add_argument("output"), GPG_FILES)
    init.set_defaults(func=cmd_init)
    validate = secrets_sub.add_parser("validate", help="decrypt and validate (no network)")
    complete_with(validate.add_argument("input"), GPG_FILES)
    validate.set_defaults(func=cmd_validate)

    kube = commands.add_parser(
        "kubeconfig", help="save the cluster's kubeconfig (from the R2 state) for kubectl"
    )
    complete_with(kube.add_argument("input", help="the GPG-encrypted input file"), GPG_FILES)
    complete_with(
        kube.add_argument("--output", default=str(DEFAULT_DESTINATION), help="where to write it"),
        YAML_FILES,
    )
    complete_with(kube.add_argument("--workdir", default=str(DEFAULT_WORKDIR)), DIRECTORIES)
    complete_with(
        kube.add_argument("--repo", help="HomeLab checkout (default: the one this tool lives in)"),
        DIRECTORIES,
    )
    kube.set_defaults(func=cmd_kubeconfig, plan=False, phase=None, allow_destructive=None)

    completion = commands.add_parser(
        "completion", help="print the shell code that enables tab completion"
    )
    completion.add_argument("shell", choices=SHELLS)
    completion.set_defaults(func=cmd_completion)

    state = commands.add_parser("state", help="the OpenTofu state in R2, with locking (CI)")
    state_sub = state.add_subparsers(dest="action", required=True)
    for name, text in (("pull", "download a fresh copy"), ("push", "upload if R2 is unchanged")):
        sub = state_sub.add_parser(name, help=text)
        complete_with(sub.add_argument("directory"), DIRECTORIES)
        sub.set_defaults(func=cmd_state)
    for name, text in (("lock", "take the exclusive lock"), ("unlock", "release our lock")):
        state_sub.add_parser(name, help=text).set_defaults(func=cmd_state)

    upgrade = commands.add_parser(
        "cluster-upgrade", help="roll Talos + Kubernetes to the versions in the tfvars (CI)"
    )
    upgrade.add_argument("--talosconfig", required=True)
    upgrade.add_argument("--kubeconfig", required=True)
    complete_with(
        upgrade.add_argument("--tfvars", required=True, help="talos_cluster.auto.tfvars"),
        TFVARS_FILES,
    )
    upgrade.add_argument("--plan", action="store_true", help="observe only; change nothing")
    upgrade.add_argument("--skip-kubernetes", action="store_true", help="Talos only")
    upgrade.set_defaults(func=cmd_cluster_upgrade)

    run = commands.add_parser("run", help="bring the lab up (idempotent)")
    complete_with(run.add_argument("input", help="the GPG-encrypted input file"), GPG_FILES)
    run.add_argument("--plan", action="store_true", help="observe only; change nothing")
    run.add_argument("--phase", action="append", choices=phases.PHASE_NAMES, help="run only this")
    run.add_argument("--allow-destructive", action="append", choices=DESTRUCTIVE)
    complete_with(run.add_argument("--workdir", default=str(DEFAULT_WORKDIR)), DIRECTORIES)
    complete_with(
        run.add_argument("--repo", help="HomeLab checkout (default: the one this tool lives in)"),
        DIRECTORIES,
    )
    run.set_defaults(func=cmd_run)
    return root


def main(argv: Sequence[str] | None = None) -> int:
    root = parser()
    argcomplete.autocomplete(root)  # answers a tab-completion request and exits; else a no-op
    args = root.parse_args(argv)
    configure_logging(verbose=args.verbose)
    harden_process()
    try:
        return int(args.func(args))
    except BootstrapError as error:
        log.error("error: %s", scrub(str(error)))
        return 1
    except KeyboardInterrupt:
        log.error("interrupted; re-run to converge")
        return 130
    except Exception as error:
        log.error("unexpected %s: %s", type(error).__name__, scrub(str(error)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
