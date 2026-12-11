# Phase 0 — Host prep runbook (`hp` / Proxmox 10.10.6.5)

Host-level changes made directly on the Proxmox node `hp`. These are **not** managed by OpenTofu
(they configure the hypervisor itself), so they're recorded here for reproducibility / rebuild.
Everything from Phase 2 onward *is* in `tofu/` + `k8s/`.

Verified complete: 2026-12-02. Host: `hp`, PVE 9.3.1, 64c / 62 GiB, ZFS `rpool`, Quadro RTX 4000.

## 1. OpenTofu Proxmox API token (least-privilege)
```sh
pveum role add TofuProvisioner --privs "VM.Allocate,VM.Clone,VM.Config.CDROM,VM.Config.CPU,\
VM.Config.Cloudinit,VM.Config.Disk,VM.Config.HWType,VM.Config.Memory,VM.Config.Network,\
VM.Config.Options,VM.Audit,VM.GuestAgent.Audit,VM.Console,VM.Migrate,VM.PowerMgmt,Datastore.Allocate,\
Datastore.AllocateSpace,Datastore.AllocateTemplate,Datastore.Audit,Pool.Allocate,Pool.Audit,\
Sys.Audit,Sys.Console,Sys.Modify,SDN.Use,Mapping.Audit,Mapping.Use"
pveum user add tofu@pve
pveum aclmod / --user tofu@pve --role TofuProvisioner
pveum user token add tofu@pve provider --privsep 0   # secret shown ONCE
```
Token id: `tofu@pve!provider`. Secret stored on `hp` at `/root/.tofu-proxmox-token.json` (mode 600).
**Action for operator:** copy the secret into a GitHub Actions secret (`TF_VAR_proxmox_api_token`)
and your local env, then delete the file from `hp`.

## 2. `vmbr0` made VLAN-aware (so VMs can tag into VLAN 3/4/5)
`/etc/network/interfaces` — added to the `vmbr0` stanza:
```
	bridge-vlan-aware yes
	bridge-vids 2-4094
```
Management stays untagged → the MikroTik `bond-proxmox` port (`pvid=6`) maps it to VLAN 6.
Do **not** add `bridge-pvid` — it strands the host's management IP.
Applied with `ifreload -a`. (A 240 s systemd auto-revert was used as a safety net during the change.)

## 3. ZFS ARC cap
Already set: `/etc/modprobe.d/zfs.conf` → `options zfs zfs_arc_max=6719275008` (~6.25 GiB). No change.

## 4. IOMMU + GPU bound to `vfio-pci` (for passthrough to the Talos GPU worker)
`/etc/kernel/cmdline` (append): `intel_iommu=on iommu=pt` → `proxmox-boot-tool refresh`
`/etc/modules-load.d/vfio.conf`:
```
vfio
vfio_pci
vfio_iommu_type1
```
`/etc/modprobe.d/vfio.conf`:
```
options vfio-pci ids=10de:1eb1,10de:10f8,10de:1ad8,10de:1ad9 disable_vga=1
softdep nouveau pre: vfio-pci
softdep nvidiafb pre: vfio-pci
softdep snd_hda_intel pre: vfio-pci
softdep xhci_pci pre: vfio-pci
```
`/etc/modprobe.d/blacklist-gpu.conf`:
```
blacklist nouveau
blacklist nvidiafb
blacklist i2c_nvidia_gpu
```
Then `update-initramfs -u -k all` + reboot. Verified: IOMMU enabled; all 4 functions of
`0000:2d:00` (`.0 .1 .2 .3`) on `vfio-pci`; IOMMU group 1 = exactly those 4 (clean isolation).

## 5. Proxmox PCI resource mapping for the GPU
```sh
pvesh create /cluster/mapping/pci --id gpu-rtx4000 \
  --map "node=hp,path=0000:2d:00.0,id=10de:1eb1,iommugroup=1,subsystem-id=103c:12a0"
```
VMs reference `hostpci0: mapping=gpu-rtx4000`, usable by the `tofu@pve` token via `Mapping.Use`.

## 5b. Proxmox USB resource mapping for the Google Coral
The Coral USB Accelerator is `1a6e:089a` until its firmware is loaded, then re-enumerates as
`18d1:9302`. A passthrough by vendor:product therefore breaks on first use, so the mapping pins the
physical **port** (sysfs name `<bus>-<port>`, e.g. `2-1`). Leave the Coral in its port; if it
moves (or another device takes its port) the mapping must be re-pointed, otherwise the VM fails to
start with `USB Mapping invalid … 'id' does not match`.
```sh
# find the Coral's port: the line with 1a6e:089a (or 18d1:9302 once its firmware is loaded)
for d in /sys/bus/usb/devices/[0-9]*-[0-9]*; do
  printf '%s %s:%s\n' "${d##*/}" "$(cat $d/idVendor)" "$(cat $d/idProduct)"
done
pvesh create /cluster/mapping/usb --id coral-usb --map "node=hp,id=1a6e:089a,path=<port>"   # first time
pvesh set    /cluster/mapping/usb/coral-usb --map "node=hp,id=1a6e:089a,path=<port>"        # it moved
```
Referenced from `usb_mappings` in `tofu/clusters/prod/talos_nodes.auto.tfvars`; usable by the
`tofu@pve` token via `Mapping.Use`. Create it **before** merging the PR that references it, or the
apply fails. `homelab-bootstrap run` does both for you (input `proxmox.usb`): it detects the port
from sysfs, creates the mapping, and on a later run re-points it when the Coral sits in another
port. If the Coral is unplugged and another device holds the mapped port it only warns. If PVE
re-matches by id after the firmware load, set the mapping to path only.

## 6. VLAN-4 addressing
No DHCP changes needed: cluster node IPs (`.10–.22`) and LB VIPs (`.60–.90`) are below the
VLAN-4 DHCP pool (`10.10.4.100–.250`), so there is no collision.

---
Next: **Phase 2** — OpenTofu module (`tofu/modules/talos-cluster/`) provisions the Talos VMs.
