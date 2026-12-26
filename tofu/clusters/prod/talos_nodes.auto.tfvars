# prod cluster node map — THE surface for managing VMs via Git.
# Add a worker  = add one entry here -> PR -> GitHub Actions `tofu apply`.
# Remove a worker = delete its entry (drain in k8s first).
#
# Fields:
#   host_node    Proxmox node that runs the VM (single host for now = "hp")
#   machine_type "controlplane" | "worker"
#   gpu          true => RTX 4000 PCIe passthrough + NVIDIA Talos image + cpu=host
#   usb_mappings optional list of Proxmox USB resource-mapping names to pass through
#                (create each on the host first: docs/host-prep.md §5b)
#   node_labels  optional map of extra Kubernetes node labels (e.g. coral.ai/edgetpu=usb)
#   ram_floating optional balloon minimum in MiB (0/omitted = off): Proxmox takes memory back from the guest down to this when the host
#                is over 80% used; not for gpu nodes (passthrough pins all RAM)
#   ip           static node IP on VLAN 4 (below the DHCP pool .100)
#   mac_address  stable MAC (QEMU OUI bc:24:11); keep unique
#   vm_id        Proxmox VMID (4100-range: 4 = VLAN, keeps IDs > 100)
#   cpu / ram    vCPU / MiB
#   disk         OS disk GiB (thin on rpool); app data uses PVCs, not this disk

talos_nodes = {
  "prod-cp-00" = {
    host_node    = "hp"
    machine_type = "controlplane"
    gpu          = false
    ip           = "10.10.4.11"
    mac_address  = "bc:24:11:04:11:00"
    vm_id        = 4110
    cpu          = 4
    ram          = 6144
    ram_floating = 0 # NO ballooning: with a 4 GiB floor the host (87 % used, no swap) shrank this VM to 3.7 GiB; it sat at 86 %, kube-apiserver was killed (137) and the API timed out against etcd, so every CNPG primary lost its lease and restarted (2026-12-26, twice). It uses ~2.8 GiB; 6 GiB is fixed headroom
    disk         = 40
  }
  "prod-work-00" = {
    host_node    = "hp"
    machine_type = "worker"
    gpu          = false
    ip           = "10.10.4.12"
    mac_address  = "bc:24:11:04:12:00"
    vm_id        = 4120
    cpu          = 6
    ram          = 12288
    ram_floating = 0 # NO ballooning: the scheduler counts pod REQUESTS (9.4 GiB here), not use (6 GiB). With a floor of 8 GiB the guest shrank to 7.4 GiB allocatable on a restart and pods stopped scheduling (2026-12-17)
    disk         = 100
  }
  "prod-work-01" = {
    host_node    = "hp"
    machine_type = "worker"
    gpu          = false
    ip           = "10.10.4.13"
    mac_address  = "bc:24:11:04:13:00"
    vm_id        = 4130
    cpu          = 6
    ram          = 12288
    ram_floating = 0 # NO ballooning, see prod-work-00: a floor must stay above the pod requests + system (4.3 GiB now, more as pods move here)
    disk         = 100
  }
  "prod-work-gpu-00" = {
    host_node    = "hp"
    machine_type = "worker"
    gpu          = true                           # RTX 4000 passthrough; runs Frigate + Ollama
    usb_mappings = ["coral-usb"]                  # Google Coral USB Accelerator for Frigate
    node_labels  = { "coral.ai/edgetpu" = "usb" } # this node owns the Coral: Frigate selects on it
    ip           = "10.10.4.17"
    mac_address  = "bc:24:11:04:17:00"
    vm_id        = 4140
    cpu          = 8
    ram          = 20480 # passthrough pins ALL of it (no ballooning). Real peak ~14-16 GiB: Frigate 6-8, llama.cpp 4, Jellyfin + 4 arr/download apps ~2, system ~1.5; 24 GiB held ~8 GiB of processes. 16 GiB ran out (2026-12-16)
    disk         = 200
  }
}
