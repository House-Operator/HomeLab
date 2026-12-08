"""Install the pinned k3d release binary, verified against its pinned SHA-256.

Replaces `curl ... install.sh | bash`: nothing is executable until the downloaded bytes match
the digest committed in `config.K3D_RELEASE`, every hop is HTTPS, and the binary is moved
into place atomically.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import platform
import tempfile
import urllib.request
from pathlib import Path
from typing import IO

from k3d_ci.config import K3D_RELEASE, K3dRelease
from k3d_ci.console import log
from k3d_ci.errors import ConfigurationError, VerificationError
from k3d_ci.secure_http import download_opener, require_https

DOWNLOAD_LIMIT_BYTES = 256 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 60
EXECUTABLE_MODE = 0o755
ARCHITECTURES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def current_platform() -> str:
    """`<os>-<arch>` as used in k3d's release asset names, e.g. `linux-amd64`."""
    machine = platform.machine().lower()
    return f"{platform.system().lower()}-{ARCHITECTURES.get(machine, machine)}"


class K3dInstaller:
    def __init__(
        self,
        release: K3dRelease = K3D_RELEASE,
        *,
        platform_name: str | None = None,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        self._release = release
        self._platform = platform_name or current_platform()
        self._opener = opener or download_opener()

    def install(self, destination: Path) -> Path:
        expected = self._release.sha256.get(self._platform)
        if expected is None:
            supported = ", ".join(sorted(self._release.sha256))
            raise ConfigurationError(
                f"no pinned k3d {self._release.version} digest for {self._platform} "
                f"(supported: {supported})"
            )
        destination.mkdir(parents=True, exist_ok=True)
        target = destination / "k3d"
        url = require_https(self._release.download_url(self._platform))
        log.info("downloading k3d %s for %s", self._release.version, self._platform)
        descriptor, name = tempfile.mkstemp(dir=destination, prefix=".k3d-")  # private (0600)
        partial = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as sink:
                actual = self._download(url, sink)
            self._verify(actual, expected)
            partial.chmod(EXECUTABLE_MODE)
            partial.replace(target)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        log.info("installed %s (sha256 verified)", target)
        return target

    def _verify(self, actual: str, expected: str) -> None:
        if not hmac.compare_digest(actual, expected):
            raise VerificationError(
                f"k3d {self._release.version} checksum mismatch: expected {expected}, got {actual}"
            )

    def _download(self, url: str, sink: IO[bytes]) -> str:
        digest = hashlib.sha256()
        received = 0
        with self._opener.open(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            while chunk := response.read(CHUNK_BYTES):
                received += len(chunk)
                if received > DOWNLOAD_LIMIT_BYTES:
                    raise VerificationError(f"download exceeds {DOWNLOAD_LIMIT_BYTES} bytes")
                digest.update(chunk)
                sink.write(chunk)
        return digest.hexdigest()
