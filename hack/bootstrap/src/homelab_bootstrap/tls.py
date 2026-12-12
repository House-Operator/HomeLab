"""TLS trust for the HomeLab's own HTTPS endpoints (vault.lan, zigbee2mqtt.lan, ...).

They are served with certificates of the cluster's internal CA (cert-manager `internal-ca`),
whose PUBLIC certificate is committed as `ci/internal-ca.crt`. Python's default trust store
does not know it, so clients add it on top of the system roots (the roots stay: the same
clients also talk to api.github.com). `HOMELAB_INTERNAL_CA` overrides the file; without it
`ci/internal-ca.crt` relative to the working directory (the repo checkout in CI) is used
when present.
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from pathlib import Path

CA_ENV = "HOMELAB_INTERNAL_CA"
CA_DEFAULT = Path("ci/internal-ca.crt")


def internal_ca_file(env: Mapping[str, str] | None = None) -> Path | None:
    environment = os.environ if env is None else env
    configured = environment.get(CA_ENV)
    if configured:
        return Path(configured)
    return CA_DEFAULT if CA_DEFAULT.is_file() else None


def trust_context(env: Mapping[str, str] | None = None) -> ssl.SSLContext:
    """System roots + the internal CA (when one is configured and readable)."""
    context = ssl.create_default_context()
    ca = internal_ca_file(env)
    if ca is not None:
        context.load_verify_locations(cafile=str(ca))
    return context
