"""Roll Talos OS and Kubernetes to the versions the repo asks for.

The repo is the source of truth: `talos_version` and `kubernetes_version` in
tofu/clusters/prod/talos_cluster.auto.tfvars (Renovate bumps them). This compares them with the
LIVE cluster and upgrades what is behind, so it is idempotent and needs no node list: the nodes are
discovered from the cluster itself (`talosctl get members`), which means a worker added later is
included automatically, with the installer image (and so the system extensions / GPU schematic) it
already runs.

Order: Talos on every node, control plane first and one node at a time, waiting for a healthy
cluster in between; then Kubernetes (`talosctl upgrade-k8s`, which rolls the control plane and the
kubelets). Nothing is downgraded and no minor version is skipped.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError, ConfigurationError
from homelab_bootstrap.proc import Runner

CONTROL_PLANE = "controlplane"
UPGRADE_TIMEOUT = 40 * 60  # seconds for one node (drain + install + reboot)
HEALTH_WAIT = "10m"
K8S_UPGRADE_TIMEOUT = 30 * 60
VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
TFVAR = r'^[ \t]*{name}[ \t]*=[ \t]*"([^"]+)"'


@dataclass(frozen=True)
class Node:
    name: str
    address: str
    role: str
    version: str  # the Talos version it runs, e.g. v1.14.7

    @property
    def control_plane(self) -> bool:
        return self.role == CONTROL_PLANE


@dataclass(frozen=True)
class Desired:
    talos: str
    kubernetes: str


def parse_version(text: str) -> tuple[int, int, int]:
    match = VERSION.match(text.strip())
    if match is None:
        raise ConfigurationError(f"not a version like v1.2.3: {text!r}")
    return int(match[1]), int(match[2]), int(match[3])


def read_desired(tfvars: Path) -> Desired:
    """The versions the repo asks for, from the cluster tfvars (uncommented assignments only)."""
    text = tfvars.read_text()
    found: dict[str, str] = {}
    for name in ("talos_version", "kubernetes_version"):
        match = re.search(TFVAR.format(name=name), text, re.MULTILINE)
        if match is None:
            raise ConfigurationError(f"{name} not found in {tfvars}")
        parse_version(match[1])
        found[name] = match[1]
    return Desired(found["talos_version"], found["kubernetes_version"])


def check_step(current: str, wanted: str, what: str) -> int:
    """-1 behind (upgrade), 0 equal, 1 ahead (leave alone). Refuses to skip a minor version."""
    have, want = parse_version(current), parse_version(wanted)
    if have == want:
        return 0
    if have > want:
        return 1
    if have[0] != want[0] or want[1] - have[1] > 1:
        raise BootstrapError(
            f"{what}: {current} -> {wanted} skips a minor version; upgrade one minor at a time "
            "(set the intermediate version first)"
        )
    return -1


# ── discovery ─────────────────────────────────────────────────────────────────────────


def _json_objects(text: str) -> Iterator[dict[str, Any]]:
    """`talosctl get -o json` prints one JSON object per resource, back to back."""
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            return
        obj, index = decoder.raw_decode(text, index)
        yield cast("dict[str, Any]", obj)


def endpoint_of(talosconfig: Path) -> str:
    """The first endpoint of the talosconfig's current context (a control plane or the VIP)."""
    loaded: object = YAML(typ="safe").load(talosconfig.read_text())  # pyright: ignore[reportUnknownMemberType]
    data = cast("dict[str, Any]", loaded or {})
    contexts = cast("dict[str, Any]", data.get("contexts") or {})
    context = cast("dict[str, Any]", contexts.get(str(data.get("context"))) or {})
    endpoints = cast("list[str]", context.get("endpoints") or [])
    if not endpoints:
        raise ConfigurationError(f"no endpoints in the current context of {talosconfig}")
    return str(endpoints[0])


class Cluster:
    """talosctl / kubectl against one cluster, through the audited Runner."""

    def __init__(self, runner: Runner, talosconfig: Path, kubeconfig: Path) -> None:
        self.runner = runner
        self.talosconfig = talosconfig
        self.kubeconfig = kubeconfig
        self.endpoint = endpoint_of(talosconfig)

    def talosctl(
        self, *args: str, nodes: str | None = None, mutating: bool = False, timeout: float = 900
    ) -> str:
        node = ("--nodes", nodes) if nodes else ()
        return self.runner.run(
            "talosctl", "--talosconfig", str(self.talosconfig), *node, *args,
            mutating=mutating, timeout=timeout,
        ).stdout  # fmt: skip

    def kubectl(self, *args: str) -> str:
        return self.runner.run("kubectl", "--kubeconfig", str(self.kubeconfig), *args).stdout

    def nodes(self) -> list[Node]:
        """Every member of the cluster, control planes first (by name within a role)."""
        found: list[Node] = []
        out = self.talosctl("get", "members", "-o", "json", nodes=self.endpoint)
        for obj in _json_objects(out):
            spec = cast("dict[str, Any]", obj.get("spec") or {})
            meta = cast("dict[str, Any]", obj.get("metadata") or {})
            addresses = [a for a in cast("list[str]", spec.get("addresses") or []) if _is_ipv4(a)]
            system = str(spec.get("operatingSystem", ""))
            version = system.rpartition("(")[2].rstrip(")").strip()
            if not addresses or not VERSION.match(version):
                raise BootstrapError(f"cannot read address/version of member {meta.get('id')}")
            found.append(
                Node(str(meta.get("id")), addresses[0], str(spec.get("machineType")), version)
            )
        if not found:
            raise BootstrapError("talosctl returned no cluster members")
        return sorted(found, key=lambda n: (not n.control_plane, n.name))

    def installer_image(self, node: Node) -> str:
        out = self.talosctl("get", "machineconfig", "-o", "yaml", nodes=node.address)
        image = find_installer_image(out)
        if image is None:
            raise BootstrapError(
                f"{node.name}: its machine config has no installer image (UnattendedInstallConfig)"
            )
        return image

    def wait_healthy(self, nodes: list[Node]) -> None:
        planes = ",".join(n.address for n in nodes if n.control_plane)
        workers = ",".join(n.address for n in nodes if not n.control_plane)
        args = ["health", "--control-plane-nodes", planes, "--wait-timeout", HEALTH_WAIT]
        if workers:
            args += ["--worker-nodes", workers]
        self.talosctl(*args, nodes=self.endpoint, timeout=15 * 60)

    def kubernetes_versions(self) -> tuple[str, list[str]]:
        """(API server version, kubelet version of every node)."""
        server = json.loads(self.kubectl("version", "-o", "json"))["serverVersion"]["gitVersion"]
        listed = cast("dict[str, Any]", json.loads(self.kubectl("get", "nodes", "-o", "json")))
        kubelets = [str(i["status"]["nodeInfo"]["kubeletVersion"]) for i in listed.get("items", [])]
        return str(server), kubelets


def _is_ipv4(text: str) -> bool:
    try:
        return ipaddress.ip_address(text).version == 4  # noqa: PLR2004
    except ValueError:
        return False


def _documents(text: str) -> Iterator[Any]:
    try:
        docs = list(YAML(typ="safe").load_all(text))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    except YAMLError:
        return
    for doc in docs:
        if isinstance(doc, dict) and isinstance(cast("dict[str, Any]", doc).get("spec"), str):
            # `talosctl get machineconfig -o yaml` carries the config as a text block in `spec`
            yield from _documents(cast("str", cast("dict[str, Any]", doc)["spec"]))
        else:
            yield doc


def _find_image(node: object) -> str | None:
    if isinstance(node, dict):
        mapping = cast("dict[str, Any]", node)
        installer = mapping.get("installer")
        if isinstance(installer, dict):
            image = cast("dict[str, Any]", installer).get("image")
            if isinstance(image, str) and image:
                return image
        for value in mapping.values():
            if (found := _find_image(value)) is not None:
                return found
    elif isinstance(node, list):
        for value in cast("list[Any]", node):
            if (found := _find_image(value)) is not None:
                return found
    return None


def find_installer_image(machineconfig: str) -> str | None:
    """The node's installer image (Image Factory URL incl. its schematic) from its live config."""
    for doc in _documents(machineconfig):
        if (image := _find_image(doc)) is not None:
            return image
    return None


def with_version(image: str, version: str) -> str:
    """The same image (same schematic, so the same extensions) at another Talos version."""
    head, slash, last = image.rpartition("/")
    return f"{head}{slash}{last.partition(':')[0]}:{version}"


# ── upgrades ──────────────────────────────────────────────────────────────────────────


def upgrade_talos(cluster: Cluster, desired: Desired) -> None:
    nodes = cluster.nodes()
    log.info(
        "talos %s wanted; running: %s",
        desired.talos, ", ".join(f"{n.name} {n.version}" for n in nodes),
    )  # fmt: skip
    behind = [n for n in nodes if check_step(n.version, desired.talos, f"Talos on {n.name}") < 0]
    for node in nodes:
        if check_step(node.version, desired.talos, node.name) > 0:
            log.warning(
                "%s runs %s, newer than the repo's %s: left alone",
                node.name, node.version, desired.talos,
            )  # fmt: skip
    if not behind:
        log.info("ok: every node runs Talos %s", desired.talos)
        return
    if sum(n.control_plane for n in nodes) == 1:
        log.warning("one control plane: the Kubernetes API is down while it reboots")
    cluster.wait_healthy(nodes)  # never start a roll on a cluster that is already unhealthy
    for node in behind:
        image = with_version(cluster.installer_image(node), desired.talos)
        log.info("upgrading %s (%s) %s -> %s", node.name, node.role, node.version, desired.talos)
        cluster.talosctl(
            "upgrade", "--image", image, "--drain", "--wait", "--timeout", "30m",
            nodes=node.address, mutating=True, timeout=UPGRADE_TIMEOUT,
        )  # fmt: skip
        if cluster.runner.plan_only:
            continue
        after = {n.name: n for n in cluster.nodes()}.get(node.name)
        if after is None or after.version != desired.talos:
            raise BootstrapError(f"{node.name} did not come back on Talos {desired.talos}")
        cluster.wait_healthy(cluster.nodes())
        log.info("ok: %s is on Talos %s", node.name, desired.talos)


def upgrade_kubernetes(cluster: Cluster, desired: Desired) -> None:
    server, kubelets = cluster.kubernetes_versions()
    log.info(
        "kubernetes %s wanted; API server %s, kubelets %s",
        desired.kubernetes, server, sorted(set(kubelets)),
    )  # fmt: skip
    state = check_step(server, desired.kubernetes, "Kubernetes API server")
    if state > 0:
        log.warning(
            "API server %s is newer than the repo's %s: left alone", server, desired.kubernetes
        )
        return
    if state == 0 and all(k == desired.kubernetes for k in kubelets):
        log.info("ok: Kubernetes %s", desired.kubernetes)
        return
    planes = [n for n in cluster.nodes() if n.control_plane]
    if not planes:
        raise BootstrapError("no control plane to run the Kubernetes upgrade against")
    target = desired.kubernetes.removeprefix("v")
    args = [
        "upgrade-k8s", "--to", target, "--with-docs=false", "--with-examples=false",
    ]  # fmt: skip
    if cluster.runner.plan_only:
        log.info("plan: the Kubernetes upgrade plan follows")
        cluster.talosctl(*args, "--dry-run", nodes=planes[0].address, timeout=K8S_UPGRADE_TIMEOUT)
        return
    log.info("upgrading Kubernetes %s -> %s", server, desired.kubernetes)
    cluster.talosctl(*args, nodes=planes[0].address, mutating=True, timeout=K8S_UPGRADE_TIMEOUT)
    server, kubelets = cluster.kubernetes_versions()
    if server != desired.kubernetes or any(k != desired.kubernetes for k in kubelets):
        raise BootstrapError(
            f"Kubernetes is at {server} / {sorted(set(kubelets))} after the upgrade"
        )
    cluster.wait_healthy(cluster.nodes())
    log.info("ok: Kubernetes %s", desired.kubernetes)


def run(
    runner: Runner, *, talosconfig: Path, kubeconfig: Path, tfvars: Path, kubernetes: bool = True
) -> None:
    desired = read_desired(tfvars)
    cluster = Cluster(runner, talosconfig, kubeconfig)
    upgrade_talos(cluster, desired)
    if kubernetes:
        upgrade_kubernetes(cluster, desired)
