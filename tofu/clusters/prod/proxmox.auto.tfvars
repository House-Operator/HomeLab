# Proxmox target for the prod cluster.
# The API TOKEN is a secret and is NOT stored here. Provide it at apply time via:
#   export TF_VAR_proxmox_api_token='tofu@pve!provider=xxxxxxxx-xxxx-...'
# (In GitHub Actions it comes from an encrypted repo/environment secret.)

proxmox = {
  name         = "hp"
  endpoint     = "https://10.10.6.5:8006/"   # PVE API on mgmt VLAN 6
  insecure     = true                         # self-signed PVE cert; set a CA bundle to harden
  node_name    = "hp"                          # single Proxmox node
  datastore_id = "local-zfs"                   # ZFS rpool (VM disks)
  image_datastore_id = "local"                 # where Talos images are downloaded
  bridge       = "vmbr0"                        # VLAN-aware bridge on bond0 (Phase 0 makes it vlan-aware)
  gpu_pci_id   = "0000:2d:00"                   # NVIDIA Quadro RTX 4000, IOMMU group 1 (whole function set)
}
