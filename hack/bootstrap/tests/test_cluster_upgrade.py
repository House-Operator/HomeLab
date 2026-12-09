# pyright: basic
"""Talos + Kubernetes upgrades: discovery is live, one node at a time, idempotent."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from conftest import FakeRunner
from homelab_bootstrap import cluster_upgrade as cu
from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.proc import Result

BASE = "factory.talos.dev/metal-installer/aaaa1111"
GPU = "factory.talos.dev/metal-installer/bbbb2222"
TFVARS = """\
cluster = {
  # talos_version = "v0.0.1"   (a comment, must be ignored)
  # renovate: datasource=github-releases depName=siderolabs/talos
  talos_version      = "v1.14.8" # latest
  # renovate: datasource=github-releases depName=kubernetes/kubernetes
  kubernetes_version = "v1.33.1"
}
"""


@dataclass
class Fake:
    """A cluster that answers talosctl / kubectl like the real one, from mutable state."""

    nodes: dict[str, dict] = field(default_factory=dict)
    kube: str = "v1.33.0"
    kubelets: dict[str, str] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    unhealthy: bool = False
    stuck: bool = False  # upgrades "succeed" but the node stays on the old version

    def add(self, name: str, ip: str, role: str, version: str, schematic: str = BASE) -> None:
        self.nodes[ip] = {"name": name, "role": role, "version": version, "schematic": schematic}
        self.kubelets[name] = self.kube

    def members(self) -> str:
        return "\n".join(
            json.dumps(
                {
                    "node": "10.0.0.1",
                    "metadata": {"id": n["name"]},
                    "spec": {
                        "addresses": ["fe80::1", ip],
                        "machineType": n["role"],
                        "operatingSystem": f"Talos ({n['version']})",
                    },
                }
            )
            for ip, n in self.nodes.items()
        )

    def machineconfig(self, ip: str) -> str:
        n = self.nodes[ip]
        body = (
            "version: v1alpha1\nmachine:\n  type: worker\n---\n"
            "apiVersion: v1alpha1\nkind: UnattendedInstallConfig\n"
            f"installer:\n  image: {n['schematic']}:{n['version']}\n"
        )
        text = "".join(f"    {line}\n" for line in body.splitlines())
        return f"node: {ip}\nmetadata:\n  id: v1alpha1\nspec: |\n{text}"

    def handler(self, tool, args, stdin, env) -> Result:
        args = list(args)
        if tool == "kubectl":
            if args[2:4] == ["version", "-o"]:
                return Result(0, json.dumps({"serverVersion": {"gitVersion": self.kube}}), "")
            items = [
                {"status": {"nodeInfo": {"kubeletVersion": v}}} for v in self.kubelets.values()
            ]
            return Result(0, json.dumps({"items": items}), "")
        node = args[args.index("--nodes") + 1] if "--nodes" in args else ""
        verb = next(a for a in args[2:] if not a.startswith("-") and a != node)
        if verb == "get" and "members" in args:
            return Result(0, self.members(), "")
        if verb == "get" and "machineconfig" in args:
            return Result(0, self.machineconfig(node), "")
        if verb == "health":
            self.log.append("health")
            return Result(1 if self.unhealthy else 0, "", "not healthy" if self.unhealthy else "")
        if verb == "upgrade":
            image = args[args.index("--image") + 1]
            assert "--drain" in args
            self.log.append(f"upgrade {self.nodes[node]['name']} {image}")
            if not self.stuck:
                self.nodes[node]["version"] = image.rpartition(":")[2]
            return Result(0, "", "")
        if verb == "upgrade-k8s":
            if "--dry-run" in args:
                self.log.append("upgrade-k8s dry-run")
                return Result(0, "plan", "")
            self.log.append(f"upgrade-k8s {args[args.index('--to') + 1]}")
            self.kube = "v" + args[args.index("--to") + 1]
            self.kubelets = dict.fromkeys(self.kubelets, self.kube)
            return Result(0, "", "")
        raise AssertionError(f"unexpected {tool} {args}")


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    talosconfig = tmp_path / "talosconfig"
    talosconfig.write_text("context: prod\ncontexts:\n  prod:\n    endpoints: [10.0.0.1]\n")
    tfvars = tmp_path / "talos_cluster.auto.tfvars"
    tfvars.write_text(TFVARS)
    return {"talosconfig": talosconfig, "kubeconfig": tmp_path / "kubeconfig", "tfvars": tfvars}


def cluster(
    fake: Fake, files: dict[str, Path], *, plan: bool = False
) -> tuple[cu.Cluster, FakeRunner]:
    runner = FakeRunner(environ={}, handler=fake.handler, plan_only=plan)
    return cu.Cluster(runner, files["talosconfig"], files["kubeconfig"]), runner


def four_nodes(version: str = "v1.14.7") -> Fake:
    fake = Fake()
    fake.add("prod-work-gpu-00", "10.0.0.14", "worker", version, GPU)
    fake.add("prod-work-00", "10.0.0.12", "worker", version)
    fake.add("prod-cp-00", "10.0.0.11", "controlplane", version)
    fake.add("prod-work-01", "10.0.0.13", "worker", version)
    return fake


def desired() -> cu.Desired:
    return cu.Desired("v1.14.8", "v1.33.1")


# ── Talos ─────────────────────────────────────────────────────────────────────────────


def test_control_plane_first_then_workers_each_with_its_own_image(files) -> None:
    fake = four_nodes()
    cl, _ = cluster(fake, files)
    cu.upgrade_talos(cl, desired())
    upgrades = [e for e in fake.log if e.startswith("upgrade ")]
    assert upgrades == [
        f"upgrade prod-cp-00 {BASE}:v1.14.8",
        f"upgrade prod-work-00 {BASE}:v1.14.8",
        f"upgrade prod-work-01 {BASE}:v1.14.8",
        f"upgrade prod-work-gpu-00 {GPU}:v1.14.8",  # the GPU node keeps its own schematic
    ]
    # healthy before the first node and after every node
    assert fake.log[0] == "health"
    assert fake.log.count("health") == 1 + 4
    assert all(n["version"] == "v1.14.8" for n in fake.nodes.values())


def test_a_worker_added_later_is_picked_up_without_any_list(files) -> None:
    fake = four_nodes("v1.14.8")  # everything already current ...
    fake.add("prod-work-02", "10.0.0.15", "worker", "v1.14.7")  # ... except the new worker
    cl, _ = cluster(fake, files)
    cu.upgrade_talos(cl, desired())
    assert [e for e in fake.log if e.startswith("upgrade ")] == [
        f"upgrade prod-work-02 {BASE}:v1.14.8"
    ]


def test_nothing_happens_when_every_node_is_current(files) -> None:
    fake = four_nodes("v1.14.8")
    cl, runner = cluster(fake, files)
    cu.upgrade_talos(cl, desired())
    assert runner.mutating_calls() == []
    assert fake.log == []  # not even a health check


def test_plan_mode_changes_nothing(files) -> None:
    fake = four_nodes()
    cl, runner = cluster(fake, files, plan=True)
    cu.upgrade_talos(cl, desired())
    assert fake.log == ["health"]  # only the read-only check ran
    assert all(n["version"] == "v1.14.7" for n in fake.nodes.values())
    assert runner.mutating_calls()  # the upgrades were recorded (and skipped), not executed


def test_an_unhealthy_cluster_is_not_rolled(files) -> None:
    fake = four_nodes()
    fake.unhealthy = True
    cl, _ = cluster(fake, files)
    with pytest.raises(AssertionError, match="not healthy"):
        cu.upgrade_talos(cl, desired())
    assert not [e for e in fake.log if e.startswith("upgrade ")]


def test_a_node_that_does_not_come_back_on_the_new_version_stops_the_roll(files) -> None:
    fake = four_nodes()
    fake.stuck = True
    cl, _ = cluster(fake, files)
    with pytest.raises(BootstrapError, match="did not come back"):
        cu.upgrade_talos(cl, desired())
    assert len([e for e in fake.log if e.startswith("upgrade ")]) == 1  # stopped at the first


def test_a_skipped_minor_version_is_refused_before_anything_runs(files) -> None:
    fake = four_nodes("v1.12.4")
    cl, _ = cluster(fake, files)
    with pytest.raises(BootstrapError, match="skips a minor version"):
        cu.upgrade_talos(cl, desired())
    assert fake.log == []


def test_a_node_newer_than_the_repo_is_left_alone(files) -> None:
    fake = four_nodes("v1.14.9")
    cl, runner = cluster(fake, files)
    cu.upgrade_talos(cl, desired())
    assert runner.mutating_calls() == []


def test_a_node_without_an_installer_image_is_an_error(files) -> None:
    fake = four_nodes()
    fake.machineconfig = lambda _ip: "node: x\nspec: |\n    version: v1alpha1\n"  # type: ignore[method-assign]
    cl, _ = cluster(fake, files)
    with pytest.raises(BootstrapError, match="no installer image"):
        cu.upgrade_talos(cl, desired())


# ── Kubernetes ────────────────────────────────────────────────────────────────────────


def test_kubernetes_is_upgraded_through_the_first_control_plane(files) -> None:
    fake = four_nodes("v1.14.8")
    cl, _ = cluster(fake, files)
    cu.upgrade_kubernetes(cl, desired())
    assert "upgrade-k8s 1.33.1" in fake.log
    assert fake.kube == "v1.33.1"


def test_kubernetes_is_left_alone_when_current(files) -> None:
    fake = four_nodes("v1.14.8")
    fake.kube = "v1.33.1"
    fake.kubelets = dict.fromkeys(fake.kubelets, "v1.33.1")
    cl, runner = cluster(fake, files)
    cu.upgrade_kubernetes(cl, desired())
    assert runner.mutating_calls() == []


def test_a_stale_kubelet_alone_triggers_the_upgrade(files) -> None:
    fake = four_nodes("v1.14.8")
    fake.kube = "v1.33.1"
    fake.kubelets = dict.fromkeys(fake.kubelets, "v1.33.1")
    fake.kubelets["prod-work-01"] = "v1.33.0"
    cl, _ = cluster(fake, files)
    cu.upgrade_kubernetes(cl, desired())
    assert "upgrade-k8s 1.33.1" in fake.log


def test_kubernetes_plan_mode_shows_the_plan_and_changes_nothing(files) -> None:
    fake = four_nodes("v1.14.8")
    cl, _ = cluster(fake, files, plan=True)
    cu.upgrade_kubernetes(cl, desired())
    assert fake.log == ["upgrade-k8s dry-run"]
    assert fake.kube == "v1.33.0"


def test_kubernetes_minor_steps_are_enforced(files) -> None:
    fake = four_nodes("v1.14.8")
    fake.kube = "v1.31.4"
    cl, _ = cluster(fake, files)
    with pytest.raises(BootstrapError, match="skips a minor version"):
        cu.upgrade_kubernetes(cl, desired())


def test_run_does_talos_before_kubernetes_and_can_skip_kubernetes(files) -> None:
    fake = four_nodes()
    runner = FakeRunner(environ={}, handler=fake.handler)
    cu.run(runner, **files)
    assert fake.log.index("upgrade-k8s 1.33.1") > max(
        i for i, e in enumerate(fake.log) if e.startswith("upgrade ")
    )
    other = four_nodes()
    cu.run(FakeRunner(environ={}, handler=other.handler), **files, kubernetes=False)
    assert not [e for e in other.log if e.startswith("upgrade-k8s")]


# ── helpers ───────────────────────────────────────────────────────────────────────────


def test_desired_versions_ignore_comments(files) -> None:
    assert cu.read_desired(files["tfvars"]) == desired()


def test_a_missing_version_is_a_configuration_error(tmp_path: Path) -> None:
    path = tmp_path / "x.tfvars"
    path.write_text('talos_version = "v1.14.8"\n')
    with pytest.raises(ConfigurationError, match="kubernetes_version"):
        cu.read_desired(path)


def test_with_version_keeps_the_schematic_and_handles_registry_ports() -> None:
    assert cu.with_version(f"{BASE}:v1.14.7", "v1.14.8") == f"{BASE}:v1.14.8"
    assert (
        cu.with_version("reg:5000/talos/installer:v1.1.1", "v1.2.3")
        == "reg:5000/talos/installer:v1.2.3"
    )
    assert (
        cu.with_version("reg:5000/talos/installer", "v1.2.3") == "reg:5000/talos/installer:v1.2.3"
    )


def test_installer_image_is_found_in_plain_and_wrapped_configs() -> None:
    plain = "apiVersion: v1alpha1\nkind: UnattendedInstallConfig\ninstaller:\n  image: a/b:v1\n"
    assert cu.find_installer_image(plain) == "a/b:v1"
    wrapped = "node: n\nspec: |\n    machine:\n      install:\n        installer: {image: c/d:v2}\n"
    assert cu.find_installer_image(wrapped) == "c/d:v2"
    assert cu.find_installer_image("not: relevant\n") is None


def test_the_endpoint_comes_from_the_current_context(tmp_path: Path) -> None:
    path = tmp_path / "t"
    path.write_text(
        "context: b\ncontexts:\n  a:\n    endpoints: [1.1.1.1]\n  b:\n    endpoints: [2.2.2.2, 3.3.3.3]\n"
    )
    assert cu.endpoint_of(path) == "2.2.2.2"
    path.write_text("context: x\ncontexts: {}\n")
    with pytest.raises(ConfigurationError, match="no endpoints"):
        cu.endpoint_of(path)


def test_version_parsing_is_strict() -> None:
    assert cu.parse_version("v1.14.8") == (1, 14, 8)
    with pytest.raises(ConfigurationError):
        cu.parse_version("1.14")
