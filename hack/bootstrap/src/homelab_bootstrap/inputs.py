"""The operator's input file: strict schema, validated before anything is touched.

The file holds only what cannot be pulled from the R2 backups (the keys to R2/restic, the
Proxmox access, the GitHub App, the tofu state passphrase and the runner's network settings).
Validation errors never echo the offending value.
"""

from __future__ import annotations

import ipaddress
import re
import string
from typing import Annotated, cast
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from homelab_bootstrap.errors import ConfigurationError
from homelab_bootstrap.redact import REDACTOR

MAPPING_ID_MAX = 63
USB_ID_PARTS = 2  # vendor:product
USB_ID_DIGITS = 4  # hex digits each
PEM = re.compile(
    r"\A-----BEGIN (?P<kind>[A-Z0-9 ]+)-----\s+(?:[A-Za-z0-9+/=\s:,.-]+)\s+"
    r"-----END (?P=kind)-----\s*\Z"
)
TOKEN = re.compile(r"\A[^@\s]+@[^!\s]+![^=\s]+=[0-9a-f-]{36}\Z")
FINGERPRINT = re.compile(r"\ASHA256:[A-Za-z0-9+/]{43}\Z")
LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
HOSTNAME = re.compile(rf"\A{LABEL}(\.{LABEL})*\Z")
MIN_PASSPHRASE = 16
MIN_SECRET = 8
VMID_MIN, VMID_MAX = 100, 999_999_999


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _check_pem(value: SecretStr, what: str) -> SecretStr:
    if not PEM.match(value.get_secret_value()):
        raise ValueError(f"{what} must be a PEM block")
    return value


def _check_len(value: SecretStr, what: str, minimum: int = MIN_SECRET) -> SecretStr:
    if len(value.get_secret_value()) < minimum:
        raise ValueError(f"{what} must be at least {minimum} characters")
    return value


class Gpu(Strict):
    """Passthrough GPU for the Talos worker (defaults: docs/host-prep.md, Quadro RTX 4000)."""

    mapping_id: str = "gpu-rtx4000"
    pci_path: str = "0000:2d:00.0"
    device_id: str = "10de:1eb1"
    subsystem_id: str = "103c:12a0"
    iommu_group: Annotated[int, Field(ge=0)] = 1
    vfio_ids: str = "10de:1eb1,10de:10f8,10de:1ad8,10de:1ad9"


_HEX = frozenset("0123456789abcdef")
_MAPPING_CHARS = frozenset(string.ascii_lowercase + string.digits + "-")


def _usb_id(value: str) -> str:
    """``vendor:product`` — two 4-digit lowercase hex numbers (no regex)."""
    parts = value.split(":")
    if len(parts) != USB_ID_PARTS or any(
        len(part) != USB_ID_DIGITS or not set(part) <= _HEX for part in parts
    ):
        raise ValueError(f"{value!r} is not a USB id like 1a6e:089a")
    return value


class UsbDevice(Strict):
    """USB device passed through to a VM, as a Proxmox USB resource mapping (docs/host-prep.md §5b).

    The physical port (``2-3`` = bus 2, port 3) is **detected** on the host from sysfs when the
    mapping is created, so it only has to be plugged in; the mapping pins that port because the
    Coral re-enumerates after its firmware loads. Every id the device can show is listed here.
    """

    mapping_id: str = "coral-usb"
    # Coral USB Accelerator: 1a6e:089a before the firmware load, 18d1:9302 after.
    device_ids: Annotated[list[str], Field(min_length=1)] = Field(
        default_factory=lambda: ["1a6e:089a", "18d1:9302"]
    )

    @field_validator("mapping_id")
    @classmethod
    def _mapping_id(cls, value: str) -> str:
        valid = (
            0 < len(value) <= MAPPING_ID_MAX
            and value[0] in string.ascii_lowercase
            and set(value) <= _MAPPING_CHARS
        )
        if not valid:
            raise ValueError(
                "mapping_id must be lowercase letters, digits and '-', start with a letter"
            )
        return value

    @field_validator("device_ids")
    @classmethod
    def _device_ids(cls, value: list[str]) -> list[str]:
        return [_usb_id(item) for item in value]


class Proxmox(Strict):
    host: str
    ssh_port: Annotated[int, Field(ge=1, le=65535)] = 22
    ssh_user: str = "root"
    ssh_private_key: SecretStr
    ssh_host_fingerprint: str
    node: str = "hp"
    bridge: str = "vmbr0"
    rootfs_storage: str = "local-zfs"
    template_storage: str = "local"
    api_token: SecretStr | None = None  # `user@realm!id=uuid`; created on an empty host
    gpu: Gpu | None = Field(default_factory=Gpu)  # null = no passthrough mapping
    # Google Coral USB Accelerator for Frigate by default; [] = no USB mappings.
    usb: list[UsbDevice] = Field(default_factory=lambda: [UsbDevice()])
    zfs_arc_max_bytes: Annotated[int, Field(ge=0)] = 6_719_275_008  # 0 = leave as is

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        try:
            ipaddress.ip_address(value)
        except ValueError:
            if not HOSTNAME.match(value):
                raise ValueError("host must be an IP address or a hostname") from None
        return value

    @field_validator("ssh_private_key")
    @classmethod
    def _key(cls, value: SecretStr) -> SecretStr:
        return _check_pem(value, "ssh_private_key")

    @field_validator("ssh_host_fingerprint")
    @classmethod
    def _fingerprint(cls, value: str) -> str:
        if not FINGERPRINT.match(value):
            raise ValueError("ssh_host_fingerprint must look like SHA256:<43 base64 chars>")
        return value

    @field_validator("api_token")
    @classmethod
    def _token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not TOKEN.match(value.get_secret_value()):
            raise ValueError("api_token must look like user@realm!id=<uuid>")
        return value


class Tofu(Strict):
    state_passphrase: SecretStr

    @field_validator("state_passphrase")
    @classmethod
    def _length(cls, value: SecretStr) -> SecretStr:
        return _check_len(value, "state_passphrase", MIN_PASSPHRASE)


class R2(Strict):
    s3_api: str
    bucket: str
    access_key_id: SecretStr
    secret_access_key: SecretStr

    @field_validator("s3_api")
    @classmethod
    def _https(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/"):
            raise ValueError("s3_api must be an https:// endpoint URL without a path")
        return value.rstrip("/")

    @field_validator("bucket")
    @classmethod
    def _bucket(cls, value: str) -> str:
        if not re.match(r"\A[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\Z", value):
            raise ValueError("bucket is not a valid bucket name")
        return value

    @field_validator("access_key_id", "secret_access_key")
    @classmethod
    def _present(cls, value: SecretStr) -> SecretStr:
        return _check_len(value, "R2 credential")


class Restic(Strict):
    password: SecretStr

    @field_validator("password")
    @classmethod
    def _length(cls, value: SecretStr) -> SecretStr:
        return _check_len(value, "restic password", MIN_PASSPHRASE)


class GitHubApp(Strict):
    app_id: Annotated[str, Field(pattern=r"^[0-9]{1,12}$")]
    installation_id: Annotated[str, Field(pattern=r"^[0-9]{1,12}$")]
    private_key: SecretStr

    @field_validator("private_key")
    @classmethod
    def _key(cls, value: SecretStr) -> SecretStr:
        return _check_pem(value, "private_key")


class GitHub(Strict):
    org: Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,39}$")] = "House-Operator"
    repo: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,100}$")] = "HomeLab"
    app: GitHubApp


class Nic(Strict):
    """One container interface; the Nth entry becomes `net<N>` / `eth<N>`."""

    vlan: Annotated[int, Field(ge=1, le=4094)] | None = None  # None = untagged
    ip: str = "dhcp"  # "dhcp" or an IPv4 address in CIDR form
    gateway: str | None = None  # only with a static ip
    firewall: bool = False

    @field_validator("ip")
    @classmethod
    def _ip(cls, value: str) -> str:
        if value == "dhcp":
            return value
        interface = ipaddress.ip_interface(value)  # ValueError -> validation error
        if "/" not in value or interface.version != 4:  # noqa: PLR2004
            raise ValueError(
                "ip must be 'dhcp' or an IPv4 address in CIDR form, e.g. 10.10.6.30/24"
            )
        return value

    @field_validator("gateway")
    @classmethod
    def _gateway(cls, value: str | None) -> str | None:
        if value is not None:
            ipaddress.IPv4Address(value)
        return value

    @model_validator(mode="after")
    def _gateway_needs_static_ip(self) -> Nic:
        if self.gateway is not None and self.ip == "dhcp":
            raise ValueError("gateway can only be set together with a static ip")
        return self


class Runner(Strict):
    vmid: Annotated[int, Field(ge=VMID_MIN, le=VMID_MAX)]
    hostname: str = "gh-runner"
    nics: Annotated[tuple[Nic, ...], Field(min_length=1, max_length=8)]
    dns: tuple[str, ...] = ()  # empty = whatever DHCP hands out
    template: Annotated[str, Field(pattern=r"^[a-z0-9_-]+:vztmpl/[A-Za-z0-9._+-]+$")]
    cores: Annotated[int, Field(ge=1, le=16)] = 2
    memory_mb: Annotated[int, Field(ge=512, le=65536)] = 2048
    swap_mb: Annotated[int, Field(ge=0, le=65536)] = 1024
    disk_gb: Annotated[int, Field(ge=8, le=1024)] = 16
    features: Annotated[str, Field(pattern=r"^[a-z]+=[01](,[a-z]+=[01])*$")] = "nesting=1"
    tags: tuple[Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+$")], ...] = ("github", "runner")

    @field_validator("hostname")
    @classmethod
    def _hostname(cls, value: str) -> str:
        if not HOSTNAME.match(value):
            raise ValueError("hostname is not valid")
        return value

    @field_validator("dns")
    @classmethod
    def _dns(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for server in value:
            ipaddress.IPv4Address(server)
        return value

    @model_validator(mode="after")
    def _one_default_route(self) -> Runner:
        if sum(1 for nic in self.nics if nic.gateway) > 1:
            raise ValueError("at most one interface may set a gateway")
        return self


class Vault(Strict):
    # Only used if R2 holds no `vault-raft` snapshot: KV entries to write into a fresh Vault.
    kv_fallback: dict[str, dict[str, SecretStr]] = Field(default_factory=dict)


class Inputs(Strict):
    proxmox: Proxmox
    tofu: Tofu
    r2: R2
    restic: Restic
    github: GitHub
    runner: Runner
    vault: Vault = Field(default_factory=Vault)

    def secret_values(self) -> list[str]:
        """Every secret in the file (for the redactor)."""
        values = [
            self.proxmox.ssh_private_key,
            self.tofu.state_passphrase,
            self.r2.access_key_id,
            self.r2.secret_access_key,
            self.restic.password,
            self.github.app.private_key,
            self.github.app.app_id,
            self.github.app.installation_id,
            *([self.proxmox.api_token] if self.proxmox.api_token else []),
            *[v for entry in self.vault.kv_fallback.values() for v in entry.values()],
        ]
        return [v.get_secret_value() if isinstance(v, SecretStr) else v for v in values]


def format_errors(error: ValidationError) -> str:
    """Field paths and messages only — never the input values."""
    lines = [
        f"  {'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    ]
    return "invalid input file:\n" + "\n".join(lines)


def parse(text: str) -> Inputs:
    """Parse and validate the decrypted YAML; registers every secret with the redactor first."""
    loader = YAML(typ="safe")
    try:
        loaded: object = loader.load(text)  # pyright: ignore[reportUnknownMemberType]
    except YAMLError:
        raise ConfigurationError("input file is not valid YAML") from None
    if not isinstance(loaded, dict):
        raise ConfigurationError("input file must be a YAML mapping")
    document = cast(dict[str, object], loaded)
    _register_raw_secrets(document)
    try:
        return Inputs.model_validate(document)
    except ValidationError as error:
        raise ConfigurationError(format_errors(error)) from None


SECRET_KEYS = frozenset(
    {
        "ssh_private_key", "state_passphrase", "access_key_id", "secret_access_key",
        "password", "private_key", "api_token",
    }
)  # fmt: skip


def _register_raw_secrets(node: object, key: str = "") -> None:
    """Register secret-looking leaves before validation so even error paths cannot print them."""
    if isinstance(node, dict):
        for name, value in cast(dict[object, object], node).items():
            if str(name) == "kv_fallback" and isinstance(value, dict):
                for entry in cast(dict[object, object], value).values():
                    if isinstance(entry, dict):
                        REDACTOR.register(
                            *[str(v) for v in cast(dict[object, object], entry).values()]
                        )
            else:
                _register_raw_secrets(value, str(name))
    elif isinstance(node, str) and key in SECRET_KEYS:
        REDACTOR.register(node)
