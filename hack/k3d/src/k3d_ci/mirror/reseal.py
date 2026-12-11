"""Re-seal every committed SealedSecret with obviously fake values for the CI controller.

The committed SealedSecrets are encrypted to the PROD controller's key and can never be
unsealed in CI. Each one is replaced by a `MockSecret` with the same name, namespace, type,
template labels/annotations and key names (key names are plaintext in a SealedSecret) but
junk values, sealed to the CI controller's certificate. The controller then unseals them,
exercising the real seal -> unseal path without any real credential ever existing.

Files are found by content (`kind: SealedSecret`), not by filename, so a new SealedSecret is
handled automatically wherever it lives and whatever it is called.
"""

from __future__ import annotations

import json
from abc import abstractmethod
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from k3d_ci.console import log
from k3d_ci.errors import ConfigurationError
from k3d_ci.models import Lenient, Text
from k3d_ci.textscan import iter_files, mentions_kind, read_text_lenient
from k3d_ci.yamlio import is_kind, load_documents, parse_documents, write_documents

SEALED_SECRET_KIND = "SealedSecret"  # noqa: S105 - a Kubernetes kind, not a secret
YAML_SUFFIXES = (".yaml", ".yml")

EMPTY_OBJECT = SecretStr("{}")
DOCKER_CONFIG_STUB = SecretStr(
    '{"auths":{"ghcr.io":{"username":"ci","password":"ci","auth":"Y2k6Y2k="}}}'
)
# A well-formed mosquitto password-file line; the hash is of nothing real.
MOSQUITTO_PASSWORD_FILE_STUB = SecretStr(
    "ci:$7$101$cistubsaltstubsalt$cistubhashstubhashstubhashstubhashstubhashAA"
)
# A minimal Dex config that starts: the committed dex-config SealedSecret holds the WHOLE
# Dex config (a generic `{}` makes Dex exit: no storage/issuer), so it gets a parseable,
# credential-free stand-in (in-memory storage, local password DB, no real connector).
DEX_CONFIG_STUB = SecretStr(
    "issuer: http://dex.ci.invalid/dex\n"
    "storage:\n"
    "  type: memory\n"
    "web:\n"
    "  http: 0.0.0.0:5556\n"
    "enablePasswordDB: true\n"
)
# oauth2-proxy refuses to start with a cookie secret that is not 16/24/32 bytes (the generic stub is 25).
OAUTH2_PROXY_COOKIE_STUB = SecretStr("ci-mock-cookie-secret-32-bytes!")


class Sealer(Protocol):
    @abstractmethod
    def seal(self, secret_manifest: str, cert: Path) -> str:
        """Seal a Secret manifest to `cert`; returns the SealedSecret as YAML."""


class FakeValues(BaseModel):
    """Obviously fake values per Secret key: parseable stubs for structured keys (so consumers
    that parse them don't crash), junk for everything else. Never a real secret, but handled
    as one anyway (`SecretStr`), so no value ever shows up in a log."""

    model_config = ConfigDict(frozen=True)

    default: SecretStr = SecretStr("ci-mock-not-a-real-secret")
    by_name: dict[str, SecretStr] = Field(
        default_factory=lambda: {
            ".dockerconfigjson": DOCKER_CONFIG_STUB,
            "config": EMPTY_OBJECT,
            "passwd": MOSQUITTO_PASSWORD_FILE_STUB,
        }
    )
    # Per-secret overrides, keyed "<namespace>/<name>/<key>": for generic key names
    # (`config.yaml`) whose stub depends on which secret they belong to.
    by_secret: dict[str, SecretStr] = Field(
        default_factory=lambda: {
            "dex/dex-config/config.yaml": DEX_CONFIG_STUB,
            "oauth2-proxy/oauth2-proxy-secrets/cookie-secret": OAUTH2_PROXY_COOKIE_STUB,
        }
    )
    by_suffix: tuple[tuple[str, SecretStr], ...] = (
        (".json", EMPTY_OBJECT),
        (".yaml", EMPTY_OBJECT),
        (".yml", EMPTY_OBJECT),
    )

    def for_key(self, key: str, *, secret: str = "") -> SecretStr:
        """The fake value for `key`; `secret` is the owning "<namespace>/<name>"."""
        if f"{secret}/{key}" in self.by_secret:
            return self.by_secret[f"{secret}/{key}"]
        if key in self.by_name:
            return self.by_name[key]
        return next(
            (value for suffix, value in self.by_suffix if key.endswith(suffix)), self.default
        )


class _ObjectMeta(Lenient):
    name: Text = ""
    namespace: Text = ""
    labels: dict[str, Text] = Field(default_factory=dict)
    annotations: dict[str, Text] = Field(default_factory=dict)


class _Template(Lenient):
    metadata: _ObjectMeta = Field(default_factory=_ObjectMeta)
    type: Text = ""


class _SealedSecretSpec(Lenient):
    template: _Template = Field(default_factory=_Template)
    encrypted_data: dict[str, Text] = Field(default_factory=dict, alias="encryptedData")


class SealedSecret(Lenient):
    """The fields of a committed SealedSecret that a replacement must keep."""

    metadata: _ObjectMeta = Field(default_factory=_ObjectMeta)
    spec: _SealedSecretSpec = Field(default_factory=_SealedSecretSpec)


class MockSecret(BaseModel):
    """The Secret sealed in place of a committed SealedSecret: same identity and key names,
    fake values (revealed only for kubeseal's stdin)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    namespace: str
    type: str
    labels: dict[str, str]
    annotations: dict[str, str]
    string_data: dict[str, SecretStr]

    @classmethod
    def replacing(cls, document: object, fake_values: FakeValues, *, source: str) -> MockSecret:
        try:
            sealed = SealedSecret.model_validate(document)
        except ValidationError as error:
            raise ConfigurationError(f"{source}: unreadable SealedSecret") from error
        template = sealed.spec.template
        name = template.metadata.name or sealed.metadata.name
        namespace = template.metadata.namespace or sealed.metadata.namespace
        if not (name and namespace):
            raise ConfigurationError(f"{source}: a SealedSecret needs a name and a namespace")
        return cls(
            name=name,
            namespace=namespace,
            type=template.type or "Opaque",
            labels=template.metadata.labels,
            annotations=template.metadata.annotations,
            string_data={
                key: fake_values.for_key(key, secret=f"{namespace}/{name}")
                for key in sealed.spec.encrypted_data
            },
        )

    def manifest(self) -> str:
        """The Secret manifest (JSON) for kubeseal's stdin; never written to disk or logged."""
        return json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {
                    "name": self.name,
                    "namespace": self.namespace,
                    "labels": self.labels,
                    "annotations": self.annotations,
                },
                "type": self.type,
                "stringData": {
                    key: value.get_secret_value() for key, value in self.string_data.items()
                },
            }
        )


def find_sealed_secret_files(root: Path) -> list[Path]:
    """YAML files under root that contain a `kind: SealedSecret` line, sorted."""
    return sorted(
        path
        for path in iter_files(root, YAML_SUFFIXES)
        if mentions_kind(read_text_lenient(path), SEALED_SECRET_KIND)
    )


class SealedSecretResealer:
    def __init__(self, sealer: Sealer, cert: Path, fake_values: FakeValues | None = None) -> None:
        self._sealer = sealer
        self._cert = cert
        self._fake_values = fake_values or FakeValues()

    def reseal_tree(self, root: Path) -> list[Path]:
        """Re-seal every SealedSecret under root; returns the files that were rewritten."""
        files = find_sealed_secret_files(root)
        log.info("reseal: found %d SealedSecret file(s) under %s", len(files), root)
        rewritten: list[Path] = []
        for path in files:
            relative = path.relative_to(root).as_posix()
            if count := self.reseal_file(path, source=relative):
                rewritten.append(path)
                log.info("  resealed: %s (%d)", relative, count)
        return rewritten

    def reseal_file(self, path: Path, *, source: str) -> int:
        """Re-seal the SealedSecret documents of one file, keeping any other documents (e.g. a
        bundled Namespace) as they are. Returns how many documents were re-sealed."""
        documents = load_documents(path)
        count = sum(is_kind(document, SEALED_SECRET_KIND) for document in documents)
        if count:
            write_documents(
                path,
                [
                    self._reseal(document, source)
                    if is_kind(document, SEALED_SECRET_KIND)
                    else document
                    for document in documents
                ],
            )
        return count

    def _reseal(self, document: object, source: str) -> Any:
        secret = MockSecret.replacing(document, self._fake_values, source=source)
        sealed = parse_documents(self._sealer.seal(secret.manifest(), self._cert))
        if len(sealed) != 1:
            raise ConfigurationError(f"{source}: kubeseal returned {len(sealed)} documents")
        return sealed[0]
