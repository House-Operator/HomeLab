"""Command line: `uv run k3d-ci <command>` (see hack/k3d/README.md)."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from k3d_ci.bootstrap import Bootstrapper
from k3d_ci.config import CiRef, ClusterConfig, RepoLayout
from k3d_ci.console import (
    append_step_summary,
    configure_logging,
    log,
    log_unexpected_error,
    section,
)
from k3d_ci.diagnostics import DiagnosticsCollector, print_failure_diagnostics
from k3d_ci.errors import ConfigurationError, K3dCiError
from k3d_ci.github import GitHubClient, GitHubRepository
from k3d_ci.installer import K3dInstaller
from k3d_ci.kube import KubeApi
from k3d_ci.mirror.builder import GitHubPublisher, MirrorBuilder, MirrorPublisher
from k3d_ci.process import CommandRunner
from k3d_ci.report import render_summary
from k3d_ci.repository import HomelabRepository
from k3d_ci.settings import Settings
from k3d_ci.smoke import SmokeTester
from k3d_ci.state import RunState
from k3d_ci.teardown import Teardown
from k3d_ci.tools.git import Git
from k3d_ci.tools.kubectl import Kubectl
from k3d_ci.tools.kubeseal import Kubeseal
from k3d_ci.validate import Validator

EXIT_OK, EXIT_FAILED, EXIT_BUG, EXIT_INTERRUPTED = 0, 1, 2, 130
DEFAULT_K3D_DESTINATION = "~/.local/bin"

type Command = Callable[[Settings, argparse.Namespace], int]


@dataclass(frozen=True)
class Context:
    """What the repository-bound commands share, built once from the environment."""

    settings: Settings
    runner: CommandRunner
    layout: RepoLayout
    cluster: ClusterConfig

    @classmethod
    def create(cls, settings: Settings) -> Context:
        runner = CommandRunner(os.environ, withheld=Settings.secret_env_names())
        layout = RepoLayout(Git(runner, Path.cwd()).toplevel())
        return cls(settings, runner, layout, ClusterConfig.load(layout.k3d_config))

    def ci_ref(self, explicit: str | None) -> CiRef:
        """The ref for a new mirror."""
        return CiRef.resolve(
            explicit, from_env=self.settings.ci_ref, github_sha=self.settings.github_sha
        )

    def known_ci_ref(self, explicit: str | None) -> CiRef | None:
        """The ref of an existing run: --ci-ref, $CI_REF or the local run state."""
        name = explicit or self.settings.ci_ref
        if not name and (state := RunState.load(self.layout.state_file)):
            name = state.ci_ref
        return CiRef.of(name) if name else None

    def github(self) -> GitHubClient | None:
        token = self.settings.github_token
        if token is None:
            return None
        return GitHubClient(
            token=token,
            repository=self._repository(),
            api_url=self.settings.github_api_url,
            graphql_url=self.settings.github_graphql_url,
        )

    def publisher(self, push_requested: bool) -> MirrorPublisher | None:
        """Publishing a public branch needs explicit consent outside CI, and a token."""
        if not (push_requested or self.settings.github_actions):
            return None
        github = self.github()
        if github is None:
            raise ConfigurationError(
                "publishing the mirror needs GITHUB_TOKEN with contents:write "
                "(locally: GITHUB_TOKEN=$(gh auth token))"
            )
        return GitHubPublisher(github)

    def _repository(self) -> GitHubRepository:
        if self.settings.github_repository:
            return GitHubRepository.parse(self.settings.github_repository)
        url = Git(self.runner, self.layout.root).remote_url()
        if url is None:
            raise ConfigurationError("set GITHUB_REPOSITORY=<owner>/<name> (no `origin` remote)")
        return GitHubRepository.from_remote_url(url)


def install_k3d(_settings: Settings, args: argparse.Namespace) -> int:
    K3dInstaller().install(Path(args.dest).expanduser())
    return EXIT_OK


def bootstrap(settings: Settings, args: argparse.Namespace) -> int:
    context = Context.create(settings)
    Bootstrapper(
        runner=context.runner,
        layout=context.layout,
        cluster=context.cluster,
        ci_ref=context.ci_ref(args.ci_ref),
        publisher=context.publisher(args.push),
    ).run()
    return EXIT_OK


def build_mirror(settings: Settings, args: argparse.Namespace) -> int:
    context = Context.create(settings)
    context.runner.require("git", "kubeseal")
    MirrorBuilder(
        runner=context.runner,
        repo_root=context.layout.root,
        sealer=Kubeseal(context.runner),
        cert=Path(args.cert),
        ci_ref=context.ci_ref(args.ci_ref),
        publisher=context.publisher(args.push),
        keep_worktree=args.keep_worktree,
    ).build()
    return EXIT_OK


def validate(settings: Settings, args: argparse.Namespace) -> int:
    context = Context.create(settings)
    ci_ref = context.known_ci_ref(args.ci_ref)
    kube_context = context.cluster.kube_context
    with KubeApi.connect(kube_context) as api:
        report = Validator(
            applications=api,
            repository=HomelabRepository(context.layout.root),
            smoke_tester=SmokeTester(Kubectl(context.runner, kube_context)),
            timings=settings.timings,
            ci_ref=ci_ref.name if ci_ref else "?",
        ).run()
        summary = render_summary(report)
        with section("DETAILED RESULTS"):
            log.info("%s", summary)
        append_step_summary(summary, settings.github_step_summary)
        if not report.passed:
            print_failure_diagnostics(api, report)
    log.info("\n%s", "VALIDATION PASSED" if report.passed else "VALIDATION FAILED")
    return EXIT_OK if report.passed else EXIT_FAILED


def diagnostics(settings: Settings, args: argparse.Namespace) -> int:
    context = Context.create(settings)
    kube_context = context.cluster.kube_context
    collector = DiagnosticsCollector(
        kube_context=kube_context, kubectl=Kubectl(context.runner, kube_context)
    )
    collector.collect(Path(args.output_dir))
    return EXIT_OK


def teardown(settings: Settings, args: argparse.Namespace) -> int:
    context = Context.create(settings)
    github: GitHubClient | None = None
    if not args.keep_branch:
        try:
            github = context.github()
        except ConfigurationError as error:
            log.warning("cannot reach GitHub to delete the mirror branch: %s", error)
    Teardown(
        runner=context.runner,
        layout=context.layout,
        cluster=context.cluster,
        ci_ref=context.known_ci_ref(args.ci_ref),
        github=github,
    ).run()
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="k3d-ci",
        description="Ephemeral k3d replica of the HomeLab GitOps stack (hack/k3d/README.md).",
        epilog="validate timings: APPEAR_TIMEOUT, HEALTH_TIMEOUT, STABLE_POLLS, POLL_INTERVAL "
        "(seconds/polls). No .env file is ever read.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="also log every command")
    commands = parser.add_subparsers(dest="name", required=True, metavar="<command>")

    def command(name: str, handler: Command, help_text: str) -> argparse.ArgumentParser:
        subparser = commands.add_parser(name, help=help_text, description=help_text)
        subparser.set_defaults(command=handler)
        return subparser

    def ci_ref_option(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument("--ci-ref", help="mirror branch (default: $CI_REF / run state)")

    def push_option(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "--push",
            action="store_true",
            help="publish the mirror as a PUBLIC branch (needs GITHUB_TOKEN; automatic in CI)",
        )

    install = command("install-k3d", install_k3d, "install the pinned, checksum-verified k3d")
    install.add_argument("--dest", default=DEFAULT_K3D_DESTINATION, help="target directory")

    bootstrap_parser = command("bootstrap", bootstrap, "create the cluster and publish the mirror")
    ci_ref_option(bootstrap_parser)
    push_option(bootstrap_parser)

    mirror = command("build-mirror", build_mirror, "build (and optionally publish) the mirror")
    mirror.add_argument("--cert", required=True, help="sealed-secrets public certificate (PEM)")
    ci_ref_option(mirror)
    push_option(mirror)
    mirror.add_argument("--keep-worktree", action="store_true", help="keep it for inspection")

    validate_parser = command("validate", validate, "wait for Argo CD and gate on app health")
    ci_ref_option(validate_parser)

    diagnostics_parser = command("diagnostics", diagnostics, "write cluster diagnostics to files")
    diagnostics_parser.add_argument("--output-dir", required=True, help="target directory")

    teardown_parser = command("teardown", teardown, "delete the cluster and the mirror branch")
    ci_ref_option(teardown_parser)
    teardown_parser.add_argument("--keep-branch", action="store_true", help="keep the branch")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings()
    except ValidationError as error:
        configure_logging(verbose=False, github_actions=False)
        problems = "; ".join(
            f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}"
            for problem in error.errors(include_input=False, include_url=False)
        )
        log.error("invalid environment: %s", problems)
        return EXIT_FAILED
    configure_logging(
        verbose=args.verbose or settings.runner_debug, github_actions=settings.github_actions
    )
    command: Command = args.command
    try:
        return command(settings, args)
    except K3dCiError as error:
        log.error("%s", error)
        return EXIT_FAILED
    except KeyboardInterrupt:
        log.error("interrupted")
        return EXIT_INTERRUPTED
    except Exception:  # last resort: report through the logger, exit non-zero
        log_unexpected_error()
        return EXIT_BUG
