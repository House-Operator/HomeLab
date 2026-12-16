"""Proxmox host: API token, GPU mapping, LXC template — and the guided host edits.

Every function observes first and only acts on a difference, so a second run issues no
mutating command. Host edits that can lock the operator out (bridge, kernel cmdline) are never
automated: they are shown as exact commands and verified afterwards.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import cast

from pydantic import SecretStr

from homelab_bootstrap.console import log
from homelab_bootstrap.context import Context
from homelab_bootstrap.errors import ConfigurationError, DestructiveActionError
from homelab_bootstrap.redact import REDACTOR
from homelab_bootstrap.ssh import Shell

ROLE = "TofuProvisioner"
USER = "tofu@pve"
TOKEN_NAME = "provider"  # noqa: S105 - an identifier, not a secret
PRIVILEGES = frozenset(
    (
        "VM.Allocate", "VM.Clone", "VM.Config.CDROM", "VM.Config.CPU", "VM.Config.Cloudinit",
        "VM.Config.Disk", "VM.Config.HWType", "VM.Config.Memory", "VM.Config.Network",
        "VM.Config.Options", "VM.Audit", "VM.GuestAgent.Audit", "VM.Console", "VM.Migrate",
        "VM.PowerMgmt",
        "Datastore.Allocate", "Datastore.AllocateSpace", "Datastore.AllocateTemplate",
        "Datastore.Audit", "Pool.Allocate", "Pool.Audit", "Sys.Audit", "Sys.Console",
        "Sys.Modify", "SDN.Use", "Mapping.Audit", "Mapping.Use",
    )
)  # fmt: skip


def _json(text: str) -> list[dict[str, object]]:
    try:
        data: object = json.loads(text or "[]")
    except ValueError:
        return []
    if isinstance(data, dict):
        data = cast(dict[str, object], data).get("data", [])
    if not isinstance(data, list):
        return []
    return [
        cast(dict[str, object], item) for item in cast(list[object], data) if isinstance(item, dict)
    ]


def ensure_api_token(ctx: Context) -> None:
    """Role, user, ACL and token for OpenTofu (docs/host-prep.md §1)."""
    shell = ctx.shell
    roles = _json(shell.sh("pveum", "role", "list", "--output-format", "json").stdout)
    role = next((r for r in roles if r.get("roleid") == ROLE), None)
    privs = ",".join(sorted(PRIVILEGES))
    if role is None:
        shell.sh("pveum", "role", "add", ROLE, "--privs", privs, mutating=True)
    elif frozenset(str(role.get("privs", "")).split(",")) != PRIVILEGES:
        shell.sh("pveum", "role", "modify", ROLE, "--privs", privs, mutating=True)

    users = _json(shell.sh("pveum", "user", "list", "--output-format", "json").stdout)
    if not any(u.get("userid") == USER for u in users):
        shell.sh("pveum", "user", "add", USER, mutating=True)

    acls = _json(shell.sh("pveum", "acl", "list", "--output-format", "json").stdout)
    if not any(
        a.get("ugid") == USER and a.get("roleid") == ROLE and a.get("path") == "/" for a in acls
    ):
        shell.sh("pveum", "aclmod", "/", "--user", USER, "--role", ROLE, mutating=True)

    _ensure_token(ctx)


def _ensure_token(ctx: Context) -> None:
    shell = ctx.shell
    tokens = _json(
        shell.sh("pveum", "user", "token", "list", USER, "--output-format", "json").stdout
    )
    exists = any(t.get("tokenid") == TOKEN_NAME for t in tokens)
    supplied = ctx.inputs.proxmox.api_token
    if exists and supplied is not None:
        if not verify_token(ctx, supplied):
            raise ConfigurationError(
                "proxmox.api_token is rejected by Proxmox (wrong secret, or the token was "
                "recreated). Fix the input file."
            )
        ctx.api_token = supplied
        log.info("ok: Proxmox API token exists and its secret was supplied")
        return
    if exists:
        # The secret is shown exactly once at creation; without it the token is unusable.
        if not ctx.destructive_allowed("proxmox-token"):
            raise DestructiveActionError(
                f"token {USER}!{TOKEN_NAME} exists but 'proxmox.api_token' is not in the input "
                "file. Add its secret, or re-run with --allow-destructive proxmox-token to "
                "delete and recreate it (the old secret in Vault becomes invalid)."
            )
        if not ctx.guide.confirm(f"Delete and recreate Proxmox token {USER}!{TOKEN_NAME}?"):
            raise DestructiveActionError("token recreation not confirmed")
        shell.sh("pveum", "user", "token", "remove", USER, TOKEN_NAME, mutating=True)
    result = shell.sh(
        "pveum", "user", "token", "add", USER, TOKEN_NAME, "--privsep", "0",
        "--output-format", "json", mutating=True,
    )  # fmt: skip
    if ctx.plan_only:
        return
    value = str(cast(dict[str, object], json.loads(result.stdout)).get("value", ""))
    full = f"{USER}!{TOKEN_NAME}={value}"
    REDACTOR.register(value, full)
    ctx.api_token = SecretStr(full)
    ctx.created_api_token = True
    log.info("created Proxmox API token %s!%s (secret kept in memory only)", USER, TOKEN_NAME)


def verify_token(ctx: Context, token: SecretStr) -> bool:
    """Ask the Proxmox API, from the host itself, whether the token works (header via stdin)."""
    out = ctx.shell.run(
        "curl -ksS -o /dev/null -w '%{http_code}' -H @- https://127.0.0.1:8006/api2/json/version",
        input_text=f"Authorization: PVEAPIToken={token.get_secret_value()}\n",
        check=False,
    )
    return out.stdout.strip() == "200"


def ensure_gpu_mapping(ctx: Context) -> None:
    gpu = ctx.inputs.proxmox.gpu
    if gpu is None:
        log.info("skip: no GPU passthrough configured")
        return
    mappings = _json(
        ctx.shell.sh("pvesh", "get", "/cluster/mapping/pci", "--output-format", "json").stdout
    )
    if any(m.get("id") == gpu.mapping_id for m in mappings):
        log.info("ok: PCI mapping %s", gpu.mapping_id)
        return
    node = ctx.inputs.proxmox.node
    mapping = (
        f"node={node},path={gpu.pci_path},id={gpu.device_id},"
        f"iommugroup={gpu.iommu_group},subsystem-id={gpu.subsystem_id}"
    )
    ctx.shell.sh(
        "pvesh", "create", "/cluster/mapping/pci", "--id", gpu.mapping_id, "--map", mapping,
        mutating=True,
    )  # fmt: skip


SYSFS_USB = "/sys/bus/usb/devices"


@dataclass(frozen=True)
class UsbPortScan:
    """USB devices attached to the Proxmox host: port path (``2-3``) -> ``vendor:product``.

    Read from sysfs, where each device directory is named exactly like the ``path=`` of a Proxmox
    USB mapping (bus-port[.port…]), so nothing is parsed out of ``lsusb`` output.
    """

    devices: Mapping[str, str]

    @classmethod
    def read(cls, shell: Shell) -> UsbPortScan:
        # The remote shell expands the globs; interface entries (2-3:1.0) have no idVendor.
        out = shell.run(
            f"grep -H . {SYSFS_USB}/*/idVendor {SYSFS_USB}/*/idProduct", check=False
        ).stdout
        return cls.parse(out)

    @classmethod
    def parse(cls, grep_output: str) -> UsbPortScan:
        fields: dict[str, dict[str, str]] = {}
        for line in grep_output.splitlines():
            file, _, value = line.rpartition(":")
            directory, _, name = file.rpartition("/")
            port = directory.rpartition("/")[2]
            if name in ("idVendor", "idProduct") and port and value:
                fields.setdefault(port, {})[name] = value.strip().lower()
        return cls(
            {
                port: f"{ids['idVendor']}:{ids['idProduct']}"
                for port, ids in fields.items()
                if len(ids) == 2  # noqa: PLR2004 - vendor and product
            }
        )

    def ports_of(self, device_ids: Collection[str]) -> dict[str, str]:
        """Port -> id of every attached device whose id is one of ``device_ids``."""
        return {port: dev for port, dev in sorted(self.devices.items()) if dev in device_ids}


def _mapped_path(entry: str, node: str) -> str | None:
    """The ``path=`` of a mapping entry (``node=hp,id=…,path=2-3``) for ``node``, if any."""
    fields: dict[str, str] = {}
    for part in entry.split(","):
        key, _, value = part.partition("=")
        fields[key] = value
    return fields.get("path") if fields.get("node") == node else None


def ensure_usb_mappings(ctx: Context) -> None:
    """Proxmox USB resource mappings (e.g. the Coral), pinned to the *detected* physical port.

    A missing mapping needs the device attached (exactly one match). An existing one is left alone
    unless the device now sits in another port, which re-points it; if the device is gone the
    mapping is left as is, with a warning when another device has taken over its port.
    """
    devices = ctx.inputs.proxmox.usb
    if not devices:
        log.info("skip: no USB passthrough configured")
        return
    existing = {
        str(m.get("id")): cast("list[str]", m.get("map") or [])
        for m in _json(
            ctx.shell.sh("pvesh", "get", "/cluster/mapping/usb", "--output-format", "json").stdout
        )
    }
    node = ctx.inputs.proxmox.node
    scan = UsbPortScan.read(ctx.shell)
    for device in devices:
        found = scan.ports_of(device.device_ids)
        if device.mapping_id in existing:
            mapped = {
                path for entry in existing[device.mapping_id] if (path := _mapped_path(entry, node))
            }
            if found.keys() & mapped:
                log.info("ok: USB mapping %s", device.mapping_id)
            elif len(found) == 1:
                ((port, dev_id),) = found.items()
                log.info(
                    "USB mapping %s: device moved to port %s, re-pointing", device.mapping_id, port
                )
                ctx.shell.sh(
                    "pvesh", "set", f"/cluster/mapping/usb/{device.mapping_id}",
                    "--map", f"node={node},id={dev_id},path={port}", mutating=True,
                )  # fmt: skip
            elif found:
                log.warning(
                    "USB mapping %s: %d matching devices (ports %s), none at the mapped port; "
                    "unplug the duplicates and re-run to re-point it",
                    device.mapping_id, len(found), ", ".join(found),
                )  # fmt: skip
            else:
                squatters = {p: scan.devices[p] for p in sorted(mapped) if p in scan.devices}
                if squatters:  # the VM would fail with "'id' does not match for '<mapping>'"
                    log.warning(
                        "USB mapping %s: device not attached, and its mapped port is now held by "
                        "%s; plug the device back in and re-run",
                        device.mapping_id,
                        ", ".join(f"{dev} at {port}" for port, dev in squatters.items()),
                    )
                else:
                    log.info("ok: USB mapping %s (device not attached)", device.mapping_id)
            continue
        if len(found) != 1:
            raise ConfigurationError(
                f"USB mapping {device.mapping_id}: expected exactly one attached device with id "
                f"{' or '.join(device.device_ids)}, found {len(found)}. Plug it in (or unplug the "
                "duplicate), or set `proxmox.usb: []` to skip."
            )
        ((port, dev_id),) = found.items()
        log.info("USB mapping %s: %s detected at port %s", device.mapping_id, dev_id, port)
        ctx.shell.sh(
            "pvesh", "create", "/cluster/mapping/usb", "--id", device.mapping_id,
            "--map", f"node={node},id={dev_id},path={port}", mutating=True,
        )  # fmt: skip


# Host-side self-heal for the Coral's USB id (docs/host-prep.md 5b): (repo file, host path, mode).
CORAL_SYNC_DIR = "hack/host/coral-usb-mapping"
CORAL_SYNC_FILES = (
    ("coral-usb-mapping.sh", "/usr/local/sbin/coral-usb-mapping", "755"),
    ("coral-usb-mapping.service", "/etc/systemd/system/coral-usb-mapping.service", "644"),
    ("99-coral-usb-mapping.rules", "/etc/udev/rules.d/99-coral-usb-mapping.rules", "644"),
)
CORAL_SYNC_UNIT = "coral-usb-mapping.service"


def ensure_usb_mapping_sync(ctx: Context) -> None:
    """Install the udev rule + service that keep the ``coral-usb`` mapping on the Coral's id.

    The Coral is 1a6e:089a until its firmware loads and 18d1:9302 after (and back after a
    reset), a mapping pins one id, and Proxmox refuses to start the VM on a mismatch. So the host
    re-points the mapping on every (re-)enumeration of the device instead of an operator doing it
    by hand. The files are compared with what is installed, so a second run changes nothing.
    """
    if not any(d.mapping_id == "coral-usb" for d in ctx.inputs.proxmox.usb):
        log.info("skip: no coral-usb passthrough configured")
        return
    changed = False
    for name, dest, mode in CORAL_SYNC_FILES:
        wanted = (ctx.repo / CORAL_SYNC_DIR / name).read_text()
        if ctx.shell.sh("cat", dest, check=False).stdout == wanted:
            continue
        ctx.shell.run(
            f"install -D -m {mode} /dev/stdin {shlex.quote(dest)}", input_text=wanted, mutating=True
        )
        changed = True
    enabled = ctx.shell.sh("systemctl", "is-enabled", CORAL_SYNC_UNIT, check=False).ok
    if not changed and enabled:
        log.info("ok: USB mapping self-heal (udev rule + %s)", CORAL_SYNC_UNIT)
        return
    log.info("USB mapping self-heal: installing the udev rule and enabling %s", CORAL_SYNC_UNIT)
    ctx.shell.run(
        "udevadm control --reload && systemctl daemon-reload "
        f"&& systemctl enable {CORAL_SYNC_UNIT} && systemctl start {CORAL_SYNC_UNIT}",
        mutating=True,
    )


def ensure_template(ctx: Context) -> None:
    storage, _, volume = ctx.inputs.runner.template.partition(":")
    name = volume.removeprefix("vztmpl/")
    listing = ctx.shell.sh("pveam", "list", storage).stdout
    if any(line.split()[:1] == [f"{storage}:vztmpl/{name}"] for line in listing.splitlines()):
        log.info("ok: template %s", name)
        return
    ctx.shell.sh("pveam", "update", mutating=True)
    ctx.shell.sh("pveam", "download", storage, name, mutating=True)


def guided_host_prep(ctx: Context) -> None:
    """The edits that can break connectivity or need a reboot: show, wait, verify."""
    shell, guide, px = ctx.shell, ctx.guide, ctx.inputs.proxmox
    bridge = px.bridge

    def vlan_aware() -> bool:
        out = shell.sh("cat", f"/sys/class/net/{bridge}/bridge/vlan_filtering", check=False)
        return out.stdout.strip() == "1"

    guide.step(
        f"make {bridge} VLAN-aware",
        "The Talos VMs tag into VLANs 3/4/5. A wrong edit can cut your management access: "
        "keep a console session open and revert with `ifreload -a` after fixing the file.",
        [
            f"nano /etc/network/interfaces   # in the 'iface {bridge}' stanza add:",
            "    bridge-vlan-aware yes",
            "    bridge-vids 2-4094",
            "# do NOT add bridge-pvid (strands the management IP)",
            "ifreload -a",
        ],
        vlan_aware,
    )

    if px.zfs_arc_max_bytes:

        def arc_capped() -> bool:
            out = shell.sh("cat", "/sys/module/zfs/parameters/zfs_arc_max", check=False)
            return out.stdout.strip() == str(px.zfs_arc_max_bytes)

        guide.step(
            "cap the ZFS ARC",
            "Leaves RAM for the VMs.",
            [
                f"echo 'options zfs zfs_arc_max={px.zfs_arc_max_bytes}' > /etc/modprobe.d/zfs.conf",
                "update-initramfs -u -k all",
                f"echo {px.zfs_arc_max_bytes} > /sys/module/zfs/parameters/zfs_arc_max",
            ],
            arc_capped,
        )

    gpu = px.gpu
    if gpu is not None:

        def on_vfio() -> bool:
            out = shell.sh("lspci", "-k", "-s", gpu.pci_path.removeprefix("0000:"), check=False)
            return "Kernel driver in use: vfio-pci" in out.stdout

        guide.step(
            "bind the GPU to vfio-pci (IOMMU passthrough)",
            "Needs a reboot. Adjust 'intel_iommu' to 'amd_iommu' on AMD. If the host boots with "
            "GRUB instead of proxmox-boot-tool, edit /etc/default/grub and run update-grub.",
            [
                "echo -n ' intel_iommu=on iommu=pt' >> /etc/kernel/cmdline",
                "proxmox-boot-tool refresh",
                "printf 'vfio\\nvfio_pci\\nvfio_iommu_type1\\n' > /etc/modules-load.d/vfio.conf",
                "cat > /etc/modprobe.d/vfio.conf <<'EOF'",
                f"options vfio-pci ids={gpu.vfio_ids} disable_vga=1",
                "softdep nouveau pre: vfio-pci",
                "softdep nvidiafb pre: vfio-pci",
                "softdep snd_hda_intel pre: vfio-pci",
                "softdep xhci_pci pre: vfio-pci",
                "EOF",
                (
                    "printf 'blacklist nouveau\\nblacklist nvidiafb\\nblacklist i2c_nvidia_gpu\\n' "
                    "> /etc/modprobe.d/blacklist-gpu.conf"
                ),
                "update-initramfs -u -k all && reboot",
                f"# afterwards: lspci -k -s {shlex.quote(gpu.pci_path.removeprefix('0000:'))}",
            ],
            on_vfio,
        )
