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
`18d1:9302` (Frigate loads it), and goes back to `1a6e:089a` whenever it is reset or replugged. A
Proxmox mapping pins ONE id (and one entry per node is all it allows), so whatever id it holds is
wrong half the time, and then the VM does not start:
`USB Mapping invalid (hardware probably changed): 'id' does not match for 'coral-usb'`. This is
what stopped `prod-work-gpu-00` (Frigate, Jellyfin, llama.cpp) during a cluster upgrade.

So nothing pins it by hand: a udev rule + a oneshot service on the Proxmox host
(`hack/host/coral-usb-mapping/`) re-point the mapping at the Coral **as it is now** (id and port) on
every (re-)enumeration and at boot. The mapping therefore always matches the device when a VM
starts. `homelab-bootstrap run` installs and verifies it (phase `proxmox`); by hand, as root on the
host, from a checkout of this repo:
```sh
d=hack/host/coral-usb-mapping
install -D -m 755 $d/coral-usb-mapping.sh        /usr/local/sbin/coral-usb-mapping
install -D -m 644 $d/coral-usb-mapping.service   /etc/systemd/system/coral-usb-mapping.service
install -D -m 644 $d/99-coral-usb-mapping.rules  /etc/udev/rules.d/99-coral-usb-mapping.rules
udevadm control --reload && systemctl daemon-reload
systemctl enable --now coral-usb-mapping.service   # also creates the mapping if it does not exist
pvesh get /cluster/mapping/usb/coral-usb --output-format json   # id= must be what lsusb shows now
journalctl -t coral-usb-mapping -n 5                              # every re-point is logged
```
Referenced from `usb_mappings` in `tofu/clusters/prod/talos_nodes.auto.tfvars`; usable by the
`tofu@pve` token via `Mapping.Use`. Create it **before** merging the PR that references it, or the
apply fails (the service creates it, so installing the self-heal is enough). If the Coral is
unplugged the mapping is left as it is, and the next event after it is plugged back fixes it.
The port is read from sysfs (`<bus>-<port>`, e.g. `2-1`), so moving the stick to another port is
also followed. The mapping check is a Proxmox-side VM start check: it is only ever correct *at the
time of the start*, which is exactly when this keeps it right.

## 6. VLAN-4 addressing
No DHCP changes needed: cluster node IPs (`.10–.22`) and LB VIPs (`.60–.90`) are below the
VLAN-4 DHCP pool (`10.10.4.100–.250`), so there is no collision.

## 7. Photo library: dataset `hdd/photos` + Proxmox storage `hdd-photos`
The Immich photo library is one CSI zvol (storage class `hdd-photos`, reclaim `Retain`) in the ZFS dataset `hdd/photos`, shared by
Immich and the downloaders the way `media-data` is shared (one node, many pods). Dataset, quota, `pvesm add`, the held `@baseline`
snapshot, sanoid snapshots and the copy/delete procedures are in [`immich.md`](immich.md).

---
Next: **Phase 2** — OpenTofu module (`tofu/modules/talos-cluster/`) provisions the Talos VMs.
