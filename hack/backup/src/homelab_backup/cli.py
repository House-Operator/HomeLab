"""homelab-backup apps|cluster — run by the backup workflows on the self-hosted runner."""

from __future__ import annotations

import argparse
import os
import resource
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from homelab_backup import apps, cluster, config
from homelab_backup.session import Session, open_session
from homelab_bootstrap.cli import clean_environment
from homelab_bootstrap.console import configure_logging, log
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.proc import Runner
from homelab_bootstrap.redact import scrub

JOBS: dict[str, tuple[str, Callable[[Session], None]]] = {
    "apps": (config.ROLE_APPS, apps.backup_apps),
    "cluster": (config.ROLE_CLUSTER, cluster.backup_cluster),
}


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="homelab-backup", description=__doc__)
    root.add_argument("job", choices=sorted(JOBS))
    root.add_argument("--repo", type=Path, default=Path.cwd(), help="HomeLab checkout")
    root.add_argument("-v", "--verbose", action="store_true")
    return root


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # no core dumps with secrets in them
    configure_logging(verbose=args.verbose)
    role, job = JOBS[args.job]
    try:
        with open_session(
            role=role, env=os.environ, runner=Runner(clean_environment()), repo=args.repo
        ) as session:
            job(session)
    except BootstrapError as error:
        log.error("%s", scrub(str(error)))
        return 1
    except Exception as error:
        log.error("unexpected %s", type(error).__name__)
        return 2
    log.info("backup %s done", args.job)
    return 0


if __name__ == "__main__":
    sys.exit(main())
