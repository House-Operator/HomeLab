"""Work directory (0700), single-run lock and the non-secret progress hint.

The hint file is never trusted to skip work — every step re-checks the real system — it only
makes `--plan` output and the final summary friendlier.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from homelab_bootstrap.errors import ConfigurationError

DEFAULT_WORKDIR = Path.home() / ".homelab-bootstrap"
SYNCED_MARKERS = (
    "onedrive", "cloudstorage", "dropbox", "icloud", "google drive", "mobile documents",
)  # fmt: skip


def ensure_workdir(path: Path) -> Path:
    if any(marker in str(path).lower() for marker in SYNCED_MARKERS):
        raise ConfigurationError("the work directory must not be inside a cloud-synced folder")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


@contextmanager
def locked(workdir: Path) -> Generator[None]:
    handle = (workdir / "run.lock").open("a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ConfigurationError("another homelab-bootstrap run is in progress") from None
        yield
    finally:
        handle.close()


def write_atomic(path: Path, data: str | bytes, mode: int = 0o600) -> None:
    raw = data.encode() if isinstance(data, str) else data
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class Progress:
    def __init__(self, workdir: Path) -> None:
        self._path = workdir / "progress.json"

    def load(self) -> dict[str, str]:
        try:
            data: object = json.loads(self._path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        items = cast(dict[object, object], data)
        return {str(k): str(v) for k, v in items.items()}

    def mark(self, phase: str, outcome: str) -> None:
        state = self.load()
        state[phase] = outcome
        write_atomic(self._path, json.dumps(state, indent=2))


def shred_dir(path: Path) -> None:
    """Overwrite then delete every file below `path` (best effort on journaling/SSD volumes)."""
    if not path.exists():
        return
    for file in (p for p in path.rglob("*") if p.is_file() and not p.is_symlink()):
        # best effort: journaling/SSD volumes may not overwrite in place, and the file may be gone
        with contextlib.suppress(OSError):
            size = file.stat().st_size
            with file.open("r+b") as handle:
                handle.write(b"\0" * size)
                handle.flush()
                os.fsync(handle.fileno())
    shutil.rmtree(path, ignore_errors=True)
