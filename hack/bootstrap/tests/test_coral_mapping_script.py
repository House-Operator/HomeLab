# pyright: basic
"""hack/host/coral-usb-mapping/coral-usb-mapping.sh against a fake sysfs and a fake pvesh.

The failure it exists for: the Coral flips between 1a6e:089a and 18d1:9302, the mapping pins one id,
and Proxmox then refuses to start the VM ("'id' does not match"). The script must keep the mapping
on whatever the device is NOW, and must not write when nothing changed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "hack/host/coral-usb-mapping/coral-usb-mapping.sh"
LOADED, UNLOADED = "18d1:9302", "1a6e:089a"

# A pvesh that keeps one mapping in a JSON file and, like Proxmox, returns the properties sorted
# (id,node,path) - not in the order they were given.
FAKE_PVESH = f"""#!{sys.executable}
import json, os, sys
state, log = os.environ["PVESH_STATE"], os.environ["PVESH_LOG"]
args = sys.argv[1:]
open(log, "a").write(" ".join(args) + "\\n")
if args[0] == "get":
    if not os.path.exists(state):
        sys.exit(2)
    print(open(state).read())
elif args[0] in ("create", "set"):
    fields = dict(p.split("=", 1) for p in args[args.index("--map") + 1].split(","))
    entry = ",".join(f"{{k}}={{fields[k]}}" for k in sorted(fields))
    open(state, "w").write(json.dumps({{"map": [entry]}}))
else:
    sys.exit(1)
"""


class Host:
    def __init__(self, tmp: Path) -> None:
        self.sysfs = tmp / "sysfs"
        self.sysfs.mkdir()
        self.state = tmp / "mapping.json"
        self.log = tmp / "pvesh.log"
        pvesh = tmp / "pvesh"
        pvesh.write_text(FAKE_PVESH)
        pvesh.chmod(0o755)
        self.env = {
            **os.environ,
            "SYSFS_USB": str(self.sysfs),
            "PVESH": str(pvesh),
            "PVESH_STATE": str(self.state),
            "PVESH_LOG": str(self.log),
            "NODE": "hp",
            "LOCKFILE": str(tmp / "lock"),
        }

    def attach(self, port: str, ident: str) -> None:
        d = self.sysfs / port
        d.mkdir(exist_ok=True)
        vendor, _, product = ident.partition(":")
        (d / "idVendor").write_text(vendor + "\n")
        (d / "idProduct").write_text(product + "\n")

    def detach(self, port: str) -> None:
        for f in (self.sysfs / port).iterdir():
            f.unlink()
        (self.sysfs / port).rmdir()

    def run(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(SCRIPT), "coral-usb", UNLOADED, LOADED],
            env=self.env, capture_output=True, text=True, check=False,
        )  # fmt: skip

    def mapping(self) -> str | None:
        return json.loads(self.state.read_text())["map"][0] if self.state.exists() else None

    def writes(self) -> int:
        if not self.log.exists():
            return 0
        return sum(1 for ln in self.log.read_text().splitlines() if ln.split()[0] != "get")


@pytest.fixture
def host(tmp_path: Path) -> Host:
    h = Host(tmp_path)
    h.attach("usb1", "1d6b:0002")  # the root hub, a disk: things that must be ignored
    h.attach("2-5", "0bda:0411")
    return h


def test_creates_the_mapping_when_it_is_missing(host: Host) -> None:
    host.attach("2-1", UNLOADED)
    assert host.run().returncode == 0
    assert host.mapping() == f"id={UNLOADED},node=hp,path=2-1"


def test_follows_the_firmware_load_and_the_reset(host: Host) -> None:
    """The incident: mapping on 1a6e:089a, the stick is now 18d1:9302 -> the VM start failed."""
    host.attach("2-1", UNLOADED)
    host.run()
    host.detach("2-1")
    host.attach("2-1", LOADED)  # Frigate loaded the firmware
    host.run()
    assert host.mapping() == f"id={LOADED},node=hp,path=2-1"
    host.detach("2-1")
    host.attach("2-1", UNLOADED)  # the stick was reset
    host.run()
    assert host.mapping() == f"id={UNLOADED},node=hp,path=2-1"


def test_follows_the_device_to_another_port(host: Host) -> None:
    host.attach("2-1", LOADED)
    host.run()
    host.detach("2-1")
    host.attach("2-9.1", LOADED)
    host.run()
    assert host.mapping() == f"id={LOADED},node=hp,path=2-9.1"


def test_a_second_run_writes_nothing(host: Host) -> None:
    host.attach("2-1", LOADED)
    host.run()
    before = host.writes()
    assert host.run().returncode == 0
    assert host.writes() == before == 1


@pytest.mark.parametrize("attached", [[], ["2-1", "2-3"]], ids=["unplugged", "two devices"])
def test_leaves_the_mapping_alone_unless_exactly_one_device(
    host: Host, attached: list[str]
) -> None:
    host.attach("2-1", LOADED)
    host.run()
    host.detach("2-1")
    for port in attached:
        host.attach(port, UNLOADED)
    result = host.run()
    assert result.returncode == 0  # not a failure: the next event fixes it
    assert host.mapping() == f"id={LOADED},node=hp,path=2-1"
