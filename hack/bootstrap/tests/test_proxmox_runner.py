# pyright: basic
"""Idempotency: every converge function run a second time issues zero mutating commands."""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable

import pytest
from pydantic import SecretStr

from conftest import SECRETS, FakeRunner, FakeShell
from homelab_bootstrap import proxmox, runner_lxc
from homelab_bootstrap.errors import ConfigurationError, DestructiveActionError
from homelab_bootstrap.github import GitHubClient
from homelab_bootstrap.inputs import UsbDevice
from homelab_bootstrap.proc import Result
from homelab_bootstrap.proxmox import UsbPortScan
from homelab_bootstrap.redact import scrub

OK = Result(0, "", "")


class FakeProxmox:
    """Just enough of pveum/pvesh/pveam/pct to observe state and apply changes."""

    def __init__(self) -> None:
        self.roles: dict[str, str] = {}
        self.users: set[str] = set()
        self.acls: set[tuple[str, str, str]] = set()
        self.tokens: set[str] = set()
        self.mappings: set[str] = set()
        self.usb_mappings: dict[str, str] = {}
        # sysfs of the host: port path -> vendor:product (the Coral sits in Bus 2 / Port 3)
        self.usb_sysfs: dict[str, str] = {
            "usb1": "1d6b:0002",
            "usb2": "1d6b:0003",
            "1-1": "0bda:5411",
            "2-5": "0bda:0411",
            "2-3": "1a6e:089a",
        }
        self.templates: set[str] = set()
        self.host_files: dict[str, str] = {}  # what `cat`/`install` see on the host
        self.sync_enabled = False  # coral-usb-mapping.service
        self.container: dict[str, str] | None = None
        self.running = False
        self.done: set[str] = set()

    def __call__(self, command: str, stdin: str | None) -> Result:
        argv = shlex.split(command)
        if argv[:3] == ["pveum", "role", "list"]:
            return Result(
                0, json.dumps([{"roleid": r, "privs": p} for r, p in self.roles.items()]), ""
            )
        if argv[:3] in (["pveum", "role", "add"], ["pveum", "role", "modify"]):
            self.roles[argv[3]] = argv[argv.index("--privs") + 1]
            return OK
        if argv[:3] == ["pveum", "user", "list"]:
            return Result(0, json.dumps([{"userid": u} for u in self.users]), "")
        if argv[:3] == ["pveum", "user", "add"]:
            self.users.add(argv[3])
            return OK
        if argv[:3] == ["pveum", "acl", "list"]:
            return Result(
                0, json.dumps([{"ugid": u, "roleid": r, "path": p} for u, r, p in self.acls]), ""
            )
        if argv[0] == "pveum" and argv[1] == "aclmod":
            self.acls.add((argv[argv.index("--user") + 1], argv[argv.index("--role") + 1], argv[2]))
            return OK
        if argv[:4] == ["pveum", "user", "token", "list"]:
            return Result(0, json.dumps([{"tokenid": t} for t in self.tokens]), "")
        if argv[:4] == ["pveum", "user", "token", "add"]:
            self.tokens.add(argv[5])
            return Result(
                0,
                json.dumps({"full-tokenid": "x", "value": "99999999-8888-7777-6666-555555555555"}),
                "",
            )
        if argv[:4] == ["pveum", "user", "token", "remove"]:
            self.tokens.discard(argv[5])
            return OK
        if argv[:3] == ["pvesh", "get", "/cluster/mapping/pci"]:
            return Result(0, json.dumps([{"id": m} for m in self.mappings]), "")
        if argv[:3] == ["pvesh", "create", "/cluster/mapping/pci"]:
            self.mappings.add(argv[argv.index("--id") + 1])
            return OK
        if argv[:3] == ["pvesh", "get", "/cluster/mapping/usb"]:
            return Result(
                0, json.dumps([{"id": m, "map": [e]} for m, e in self.usb_mappings.items()]), ""
            )
        if argv[:3] in (
            ["pvesh", "create", "/cluster/mapping/usb"],
            ["pvesh", "set", argv[2] if len(argv) > 2 else ""],
        ):
            ident = argv[argv.index("--id") + 1] if "--id" in argv else argv[2].rpartition("/")[2]
            self.usb_mappings[ident] = argv[argv.index("--map") + 1]
            return OK
        if argv[0] == "grep" and "/sys/bus/usb/devices" in command:
            lines = []
            for port, ident in self.usb_sysfs.items():
                vendor, _, product = ident.partition(":")
                lines += [
                    f"/sys/bus/usb/devices/{port}/idVendor:{vendor}",
                    f"/sys/bus/usb/devices/{port}/idProduct:{product}",
                ]
            return Result(0, "\n".join(lines) + "\n", "")
        if argv[0] == "cat":
            if argv[1] in self.host_files:
                return Result(0, self.host_files[argv[1]], "")
            return Result(1, "", "No such file")
        if argv[:2] == ["install", "-D"]:
            self.host_files[argv[-1]] = stdin or ""
            return OK
        if (
            argv[0] == "udevadm"
        ):  # `udevadm control --reload && systemctl daemon-reload && ... enable`
            self.sync_enabled = True
            return OK
        if argv[:2] == ["systemctl", "is-enabled"]:
            return OK if self.sync_enabled else Result(1, "", "disabled")
        if argv[:2] == ["pveam", "list"]:
            return Result(0, "".join(f"{t}  300MB\n" for t in self.templates), "")
        if argv[:2] == ["pveam", "download"]:
            self.templates.add(f"{argv[2]}:vztmpl/{argv[3]}")
            return OK
        if argv[0] == "pveam":
            return OK
        if argv[0] == "curl":
            return Result(0, "200", "")
        if argv[:2] == ["pct", "status"]:
            if self.container is None:
                return Result(2, "", "no such container")
            return Result(0, f"status: {'running' if self.running else 'stopped'}\n", "")
        if argv[:2] == ["pct", "create"]:
            wanted = {a[2:]: argv[i + 1] for i, a in enumerate(argv) if a.startswith("--")}
            managed = (
                "hostname",
                "cores",
                "memory",
                "swap",
                "onboot",
                "features",
                "tags",
                "nameserver",
            )
            self.container = {k: v for k, v in wanted.items() if k in managed}
            for key, value in wanted.items():
                if key.startswith("net"):
                    self.container[key] = value + ",hwaddr=BC:24:11:00:00:01,type=veth"
            self.running = True
            return OK
        if argv[:2] == ["pct", "config"]:
            assert self.container is not None
            return Result(0, "".join(f"{k}: {v}\n" for k, v in self.container.items()), "")
        if argv[:2] == ["pct", "set"]:
            assert self.container is not None
            for i, a in enumerate(argv):
                if a.startswith("--"):
                    value = argv[i + 1]
                    self.container[a[2:]] = value + (
                        ",hwaddr=BC:24:11:00:00:01" if a == "--net0" else ""
                    )
            return OK
        if argv[:2] == ["pct", "start"]:
            self.running = True
            return OK
        if argv[:2] == ["pct", "exec"]:
            return self.exec_in_container(stdin or "")
        return Result(1, "", f"unhandled: {command}")

    # in-container provisioning: probes answer from `done`, mutating scripts set markers
    PROBES: list[tuple[str, str]] = [
        ("dpkg -s", "base"), ("id runner", "user"), ("stat -c %U", "state"),
        ("test -d /opt/buildx-cache", "buildx"), ("grep -qw docker", "dockergroup"),
        ("test -x /opt/runner/config.sh", "binaries"), ("sha256sum /opt/actions", "hook"),
        ("grep -qxF", "hookenv"), ("test -f /opt/runner/.runner", "registered"),
        ("systemctl is-active", "service"),
    ]  # fmt: skip
    ACTIONS: list[tuple[str, str]] = [
        ("apt-get install", "base"), ("useradd", "user"), ("-m 0700 /opt/homelab/state", "state"),
        ("-m 0755 /opt/buildx-cache", "buildx"), ("usermod -aG docker", "dockergroup"),
        ("releases/latest", "binaries"), ("HOMELAB_HOOK_EOF", "hook"),
        ("ACTIONS_RUNNER_HOOK_JOB_STARTED", "hookenv"), ("config.sh --unattended", "registered"),
        ("svc.sh install", "service"),
    ]  # fmt: skip

    def exec_in_container(self, script: str) -> Result:
        for needle, marker in self.PROBES:
            if needle in script:
                return OK if marker in self.done else Result(1, "", "")
        for needle, marker in self.ACTIONS:
            if needle in script:
                self.done.add(marker)
        return OK


@pytest.fixture
def pve() -> FakeProxmox:
    return FakeProxmox()


def test_api_token_flow_is_idempotent(make_context, inputs, pve: FakeProxmox) -> None:
    shell = FakeShell(pve)
    ctx = make_context(shell)
    proxmox.ensure_api_token(ctx)
    assert shell.mutating()
    assert ctx.created_api_token
    assert ctx.api_token is not None
    secret = ctx.api_token.get_secret_value()
    assert "99999999-8888-7777-6666-555555555555" in secret
    assert "99999999-8888" not in scrub(f"token {secret}")  # registered with the redactor

    # second run: the operator has stored the token in the input file
    stored = inputs.model_copy(
        update={"proxmox": inputs.proxmox.model_copy(update={"api_token": SecretStr(secret)})}
    )
    shell2 = FakeShell(pve)
    ctx2 = make_context(shell2)
    ctx2.inputs = stored
    proxmox.ensure_api_token(ctx2)
    assert shell2.mutating() == []
    assert not ctx2.created_api_token


def test_existing_token_without_secret_is_never_silently_rotated(
    make_context, pve: FakeProxmox
) -> None:
    pve.tokens.add("provider")
    shell = FakeShell(pve)
    with pytest.raises(DestructiveActionError, match="proxmox-token"):
        proxmox.ensure_api_token(make_context(shell))
    assert not any("token add" in c.args[0] or "token remove" in c.args[0] for c in shell.calls)


def test_token_recreation_needs_flag_and_confirmation(make_context, pve: FakeProxmox) -> None:
    pve.tokens.add("provider")
    denied = FakeShell(pve)
    with pytest.raises(DestructiveActionError):
        proxmox.ensure_api_token(
            make_context(denied, destructive=frozenset({"proxmox-token"}), answers=["n"])
        )
    assert not denied.mutating() or all("token remove" not in c.args[0] for c in denied.mutating())
    ok = FakeShell(pve)
    ctx = make_context(ok, destructive=frozenset({"proxmox-token"}), answers=["y"])
    proxmox.ensure_api_token(ctx)
    assert ctx.created_api_token


def test_gpu_mapping_and_template_idempotent(make_context, pve: FakeProxmox) -> None:
    first = FakeShell(pve)
    ctx = make_context(first)
    proxmox.ensure_gpu_mapping(ctx)
    proxmox.ensure_template(ctx)
    assert len(first.mutating()) == 3  # create mapping, pveam update, pveam download
    second = FakeShell(pve)
    ctx2 = make_context(second)
    proxmox.ensure_gpu_mapping(ctx2)
    proxmox.ensure_template(ctx2)
    assert second.mutating() == []


def test_usb_mapping_detects_the_port_and_is_idempotent(make_context, pve: FakeProxmox) -> None:
    first = FakeShell(pve)
    proxmox.ensure_usb_mappings(make_context(first))
    assert pve.usb_mappings == {"coral-usb": "node=hp,id=1a6e:089a,path=2-3"}
    assert len(first.mutating()) == 1
    second = FakeShell(pve)
    proxmox.ensure_usb_mappings(make_context(second))
    assert second.mutating() == []


def test_usb_mapping_follows_the_device_to_another_port(make_context, pve: FakeProxmox) -> None:
    proxmox.ensure_usb_mappings(make_context(FakeShell(pve)))
    pve.usb_sysfs.pop("2-3")
    pve.usb_sysfs["2-9.1"] = "18d1:9302"  # moved, and already past its firmware load
    moved = FakeShell(pve)
    proxmox.ensure_usb_mappings(make_context(moved))
    assert pve.usb_mappings == {"coral-usb": "node=hp,id=18d1:9302,path=2-9.1"}
    assert len(moved.mutating()) == 1


def test_usb_mapping_survives_the_device_being_unplugged(make_context, pve: FakeProxmox) -> None:
    proxmox.ensure_usb_mappings(make_context(FakeShell(pve)))
    pve.usb_sysfs.pop("2-3")
    gone = FakeShell(pve)
    proxmox.ensure_usb_mappings(make_context(gone))
    assert gone.mutating() == []


def test_usb_mapping_follows_the_device_when_another_took_its_port(
    make_context, pve: FakeProxmox, caplog: pytest.LogCaptureFixture
) -> None:
    proxmox.ensure_usb_mappings(make_context(FakeShell(pve)))
    pve.usb_sysfs["2-3"] = "1058:0820"  # a disk now sits where the Coral was ...
    pve.usb_sysfs["2-1"] = "1a6e:089a"  # ... and the Coral is in another port
    moved = FakeShell(pve)
    proxmox.ensure_usb_mappings(make_context(moved))
    assert pve.usb_mappings == {"coral-usb": "node=hp,id=1a6e:089a,path=2-1"}
    assert len(moved.mutating()) == 1


def test_usb_mapping_warns_when_the_port_is_taken_and_the_device_is_gone(
    make_context, pve: FakeProxmox, caplog: pytest.LogCaptureFixture
) -> None:
    proxmox.ensure_usb_mappings(make_context(FakeShell(pve)))
    pve.usb_sysfs["2-3"] = "1058:0820"
    taken = FakeShell(pve)
    with caplog.at_level("WARNING"):
        proxmox.ensure_usb_mappings(make_context(taken))
    assert taken.mutating() == []
    assert "1058:0820 at 2-3" in caplog.text


def test_usb_mapping_self_heal_is_installed_once(make_context, pve: FakeProxmox) -> None:
    first = FakeShell(pve)
    proxmox.ensure_usb_mapping_sync(make_context(first))
    assert set(pve.host_files) == {dest for _, dest, _ in proxmox.CORAL_SYNC_FILES}
    assert pve.sync_enabled
    second = FakeShell(pve)
    proxmox.ensure_usb_mapping_sync(make_context(second))
    assert second.mutating() == []


def test_usb_mapping_self_heal_reinstalls_a_changed_file(make_context, pve: FakeProxmox) -> None:
    proxmox.ensure_usb_mapping_sync(make_context(FakeShell(pve)))
    rule = "/etc/udev/rules.d/99-coral-usb-mapping.rules"
    pve.host_files[rule] = "# edited by hand\n"
    drifted = FakeShell(pve)
    proxmox.ensure_usb_mapping_sync(make_context(drifted))
    assert pve.host_files[rule] != "# edited by hand\n"
    assert len(drifted.mutating()) == 2  # the file, then reload + enable


@pytest.mark.parametrize("attached", [[], ["2-3", "2-4"]], ids=["absent", "ambiguous"])
def test_usb_mapping_needs_exactly_one_device(
    make_context, pve: FakeProxmox, attached: list[str]
) -> None:
    del pve.usb_sysfs["2-3"]
    pve.usb_sysfs.update(dict.fromkeys(attached, "1a6e:089a"))
    with pytest.raises(ConfigurationError, match="exactly one"):
        proxmox.ensure_usb_mappings(make_context(FakeShell(pve)))
    assert not pve.usb_mappings


def test_usb_scan_ignores_hubs_interfaces_and_junk() -> None:
    scan = UsbPortScan.parse(
        "/sys/bus/usb/devices/2-3/idVendor:1A6E\n/sys/bus/usb/devices/2-3/idProduct:089a\n"
        "/sys/bus/usb/devices/2-5/idVendor:0bda\n"  # half a device: dropped
        "grep: /sys/bus/usb/devices/*/idVendor: No such file or directory\n"
    )
    assert scan.devices == {"2-3": "1a6e:089a"}


def test_usb_device_input_is_validated() -> None:
    for bad in ("coral", "1a6e:08", "1a6e:089g", "1a6e:089a:00", ""):
        with pytest.raises(ValueError, match="USB id"):
            UsbDevice(device_ids=[bad])
    with pytest.raises(ValueError, match="mapping_id"):
        UsbDevice(mapping_id="Coral; rm -rf /")
    assert UsbDevice().device_ids == ["1a6e:089a", "18d1:9302"]


def test_plan_mode_changes_nothing(make_context, pve: FakeProxmox) -> None:
    shell = FakeShell(pve)
    ctx = make_context(shell, plan=True)
    proxmox.ensure_api_token(ctx)
    proxmox.ensure_gpu_mapping(ctx)
    proxmox.ensure_usb_mappings(ctx)
    proxmox.ensure_template(ctx)
    assert not (
        pve.roles or pve.users or pve.tokens or pve.mappings or pve.usb_mappings or pve.templates
    )


def fake_github(online: Callable[[], bool]) -> GitHubClient:
    def transport(request) -> tuple[int, bytes]:
        path = request.full_url.removeprefix("https://api.github.com")
        if path.endswith("/access_tokens"):
            return 201, json.dumps({"token": "ghs_installationtoken123"}).encode()
        if path.endswith("/registration-token"):
            return 201, json.dumps({"token": "AAAAREGISTRATIONTOKEN12345"}).encode()
        if "/actions/runners" in path:
            runners = [{"name": "gh-runner", "status": "online"}] if online() else []
            return 200, json.dumps({"runners": runners}).encode()
        return 404, b"{}"

    runner = FakeRunner(environ={})
    from conftest import INPUT_YAML
    from homelab_bootstrap.inputs import parse

    return GitHubClient(runner, parse(INPUT_YAML).github, transport)


def test_runner_lxc_end_to_end_then_second_run_is_a_noop(make_context, pve: FakeProxmox) -> None:
    github = fake_github(lambda: "registered" in pve.done and "service" in pve.done)
    first = FakeShell(pve)
    ctx = make_context(first)
    runner_lxc.ensure_runner(ctx, github)
    assert {
        "base",
        "user",
        "state",
        "binaries",
        "hook",
        "hookenv",
        "registered",
        "service",
    } <= pve.done
    assert pve.container is not None
    assert not any(
        "AAAAREGISTRATIONTOKEN" in " ".join(c.args) for c in first.calls
    )  # token never in a command line

    second = FakeShell(pve)
    runner_lxc.ensure_runner(make_context(second), github)
    assert second.mutating() == []


def test_runner_registration_token_is_not_in_any_ssh_argument(
    make_context, pve: FakeProxmox
) -> None:
    github = fake_github(lambda: False)
    shell = FakeShell(pve)
    seen_stdin: list[str] = []
    original = shell.run

    def spy(command: str, **kwargs):
        if kwargs.get("input_text"):
            seen_stdin.append(kwargs["input_text"])
        return original(command, **kwargs)

    shell.run = spy  # type: ignore[method-assign]
    runner_lxc.ensure_runner(make_context(shell), github)
    assert any("AAAAREGISTRATIONTOKEN12345" in text for text in seen_stdin)  # it travels on stdin
    assert all("AAAAREGISTRATIONTOKEN12345" not in c.args[0] for c in shell.calls)


def test_runner_config_drift_is_fixed_with_one_pct_set(make_context, pve: FakeProxmox) -> None:
    github = fake_github(lambda: True)
    runner_lxc.ensure_runner(make_context(FakeShell(pve)), github)
    assert pve.container is not None
    pve.container["cores"] = "1"
    shell = FakeShell(pve)
    runner_lxc.converge_container(make_context(shell))
    sets = [c for c in shell.mutating() if "pct set" in c.args[0]]
    assert len(sets) == 1
    assert "--cores 2" in sets[0].args[0]
    assert "--memory" not in sets[0].args[0]


def test_foreign_container_at_the_vmid_is_not_adopted(make_context, pve: FakeProxmox) -> None:
    pve.container = {"hostname": "something-else", "cores": "1", "memory": "512"}
    pve.running = True
    with pytest.raises(Exception, match="different hostname"):
        runner_lxc.converge_container(make_context(FakeShell(pve)))


def test_secrets_fixture_values_are_distinct() -> None:
    assert len(set(SECRETS.values())) == len(SECRETS)


# `pct config 910` exactly as captured from the live runner (hwaddrs kept: they must be ignored)
LIVE_910 = """arch: amd64
cores: 2
features: nesting=1
hostname: gh-runner
memory: 2048
meta: ctime=1796390873,rtime=1796390873905,uid=z6qft23b4japiuylish5
net0: name=eth0,bridge=vmbr0,firewall=1,hwaddr=BC:24:11:8D:7A:05,ip=dhcp,tag=4,type=veth
net1: name=eth1,bridge=vmbr0,hwaddr=BC:24:11:76:1C:80,ip=dhcp,type=veth
onboot: 1
ostype: debian
rootfs: local-zfs:subvol-910-disk-0,size=16G
swap: 1024
tags: github;runner
unprivileged: 1
"""


def test_the_live_runner_container_is_already_converged(make_context, pve: FakeProxmox) -> None:
    pve.container = {
        key: value for key, _, value in (line.partition(": ") for line in LIVE_910.splitlines())
    }
    pve.running = True
    shell = FakeShell(pve)
    runner_lxc.converge_container(make_context(shell))
    assert shell.mutating() == []


def test_new_runner_gets_both_nics_dhcp_tags_and_no_static_ip(
    make_context, pve: FakeProxmox
) -> None:
    shell = FakeShell(pve)
    runner_lxc.converge_container(make_context(shell))
    create = next(c.args[0] for c in shell.mutating() if "pct create" in c.args[0])
    assert "--net0 name=eth0,bridge=vmbr0,tag=4,firewall=1,ip=dhcp" in create
    assert "--net1 name=eth1,bridge=vmbr0,ip=dhcp" in create
    assert "--features nesting=1" in create
    assert "--tags 'github;runner'" in create
    assert "--nameserver" not in create
    assert "--memory 2048" in create
