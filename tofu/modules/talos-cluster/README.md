# Module: talos-cluster

Reusable OpenTofu module that stands up one Talos Kubernetes cluster on Proxmox. Mirrors the
proven `vehagn/homelab` pattern. Consumed by `tofu/clusters/<name>/`.

## Inputs (contract)

| Variable | Shape | Source file in a cluster |
|---|---|---|
| `talos_nodes` | map of node objects (`host_node`, `machine_type`, `gpu`, `ip`, `mac_address`, `vm_id`, `cpu`, `ram`, `ram_floating`, `disk`) | `talos_nodes.auto.tfvars` |
| `cluster` | object (`name`, `vip`, `endpoint`, `vlan_id`, `gateway`, `dns_servers`, `talos_version`, `kubernetes_version`, `cilium_version`, `pod_cidr`, `service_cidr`) | `talos_cluster.auto.tfvars` |
| `proxmox` | object (`name`, `endpoint`, `insecure`, `node_name`, `datastore_id`, `image_datastore_id`, `bridge`, `gpu_pci_id`) | `proxmox.auto.tfvars` |
| `proxmox_api_token` | string (**secret**) | env `TF_VAR_proxmox_api_token` / CI secret |

## Files (implementation — added & validated in Phase 2)

| File | Role |
|---|---|
| `providers.tofu` | `bpg/proxmox`, `siderolabs/talos`, `hashicorp/http` (pin latest stable; avoid talos alpha) |
| `image.tofu` | Two Talos **Image Factory** schematics — `base` (`qemu-guest-agent`) and `nvidia` (`+nonfree-kmod-nvidia-production`, `nvidia-container-toolkit-production`) — downloaded to Proxmox per node |
| `virtual-machines.tofu` | `proxmox_virtual_environment_vm` `for_each = var.talos_nodes`; `q35`/`virtio-scsi-single`; `network_device.vlan_id`; dynamic `hostpci` + `cpu.type="host"` when `gpu` |
| `config.tofu` | `talos_machine_secrets`, per-node `talos_machine_configuration_apply`, `talos_machine_bootstrap` (first CP), `talos_cluster_kubeconfig`; Cilium via inline manifest |
| `inline-manifests/cilium-install.yaml` | Cilium installed at bootstrap (`kubeProxyReplacement=true`, CNI=none/kube-proxy disabled in machine config) |
| `output.tofu` | `kubeconfig`, `talosconfig` (sensitive — consumed locally, never committed) |

## Outputs
`kubeconfig`, `talosconfig` (both **sensitive**; written to gitignored paths, not committed).

## Notes
- State holds the Talos PKI (`talos_machine_secrets`) + kubeconfig → use **encrypted** state (see `backend.tofu`).
- GPU node boots the `nvidia` schematic and gets `hostpci0 = proxmox.gpu_pci_id`; others boot `base`.
- Single control-plane by design (single host); `vip` still used so adding control-planes later is non-breaking.

## Memory ballooning and rolling out a memory change

`ram_floating` (MiB, 0 = off) is the balloon minimum. With it set Proxmox adds a virtio-balloon device and `pvestatd` takes memory back from
the guest down to that size once the host is over 80% used; the guest gives up its file cache first. Without it a VM drifts toward its whole
`ram` as file cache and the host can never get it back. Not allowed on a `gpu` node (PCIe passthrough pins every page). Pick a floor above
the **pod requests** the node must hold plus ~1.5 GiB (`kubectl describe node`, "Allocated resources"), not above what the processes use: the
guest shrinks to the floor and Kubernetes schedules by requests, so a floor below them leaves pods Pending.

The balloon device and a new `ram` only take effect at the next full stop/start of the VM, so an apply **does not reboot the VM**: the VM
resource has `reboot_after_update = false`. The change waits in Proxmox ("pending") until you do it, one node at a time. The `virtio_balloon`
module is loaded on every non-GPU node regardless of its floor, so a floor can be switched on or off without touching the Talos config.

Talos config changes: `apply_mode` is `auto`, i.e. Talos reboots a node itself when a change needs it, and an apply does that on all affected
nodes at once and **without a drain**. Talos 1.14 removed the reboot detection `staged_if_needing_reboot` needed (it just resolves to `auto`).
So before an apply that changes a kernel module, install image or similar, set `apply_mode = "staged"` first and reboot node by node:
`kubectl drain ...; talosctl -n <ip> reboot; kubectl uncordon ...`. Check the plan: a changed `machine_configuration_hash` is a config change.

```sh
kubectl drain <node> --ignore-daemonsets --delete-emptydir-data   # skip for the control plane
ssh hp qm reboot <vmid>        # "reboot" = stop + start and applies the pending config (a guest reboot would not)
kubectl uncordon <node>        # when it is Ready again; wait for Ready before the next node
```

Order: workers first (work-01, work-00), the control plane last; the GPU node when it is convenient (its RAM change is pending the same way).
Check: `qm config <vmid>` shows `balloon: <floor>` and no `[PENDING]` section, `talosctl -n <ip> read /proc/modules | grep balloon`.
