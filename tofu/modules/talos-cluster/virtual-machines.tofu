resource "proxmox_virtual_environment_vm" "this" {
  for_each = var.talos_nodes

  name      = each.key
  node_name = each.value.host_node
  vm_id     = each.value.vm_id

  description = "Talos ${each.value.machine_type} — ${var.cluster.name} (managed by OpenTofu)"
  tags        = sort(compact(["talos", var.cluster.name, each.value.machine_type, each.value.gpu ? "gpu" : ""]))

  machine       = "q35"
  scsi_hardware = "virtio-scsi-single"
  bios          = "seabios"

  agent {
    enabled = true
  }

  cpu {
    cores = each.value.cpu
    type  = "host" # required for GPU passthrough; no live migration on a single host
  }

  # Memory changes (and the balloon device itself) only take effect at the next full stop/start of the VM. Never let an apply do that to
  # several nodes at once: it stays pending in Proxmox until `qm reboot <vmid>`, one node at a time (README: "Rolling out a memory change").
  reboot_after_update = false

  memory {
    dedicated = each.value.ram
    # Balloon minimum: with it set Proxmox adds a virtio-balloon device and may reclaim guest memory down to this size (see variables).
    floating = each.value.ram_floating
  }

  network_device {
    bridge      = var.proxmox.bridge
    mac_address = each.value.mac_address
    vlan_id     = var.cluster.vlan_id # <-- both clusters live on VLAN 4 (IoT)
  }

  disk {
    datastore_id = var.proxmox.datastore_id
    file_id      = proxmox_download_file.talos["${each.value.host_node}_${each.value.gpu ? "nvidia" : "base"}"].id
    interface    = "scsi0"
    file_format  = "raw"
    size         = each.value.disk
  }

  # Static IP for the node via the nocloud image's cloud-init network config,
  # so the Talos provider can reach the node to apply its machine config.
  initialization {
    datastore_id = var.proxmox.datastore_id

    ip_config {
      ipv4 {
        address = "${each.value.ip}/${var.cluster.subnet_mask}"
        gateway = var.cluster.gateway
      }
    }

    dns {
      servers = var.cluster.dns_servers
    }
  }

  # GPU passthrough via a Proxmox PCI resource mapping — only on nodes flagged gpu=true.
  dynamic "hostpci" {
    for_each = each.value.gpu ? [1] : []
    content {
      device  = "hostpci0"
      mapping = var.proxmox.gpu_mapping
      pcie    = true
      rombar  = true
    }
  }

  # USB passthrough (e.g. the Google Coral for Frigate) via Proxmox USB resource mappings, which
  # the tofu token may use through Mapping.Use (raw `host=` devices need root@pam). The mapping
  # pins the physical PORT, so it survives the Coral's re-enumeration (1a6e:089a -> 18d1:9302).
  # usb3 gives the guest an xHCI controller; the Coral needs SuperSpeed to be fast.
  dynamic "usb" {
    for_each = each.value.usb_mappings
    content {
      mapping = usb.value
      usb3    = true
    }
  }

  operating_system {
    type = "l26"
  }

  boot_order = ["scsi0"]

  # Proxmox host-boot ordering: control plane first (and given time to come up before the
  # workers start), workers together afterwards; 2 min for a graceful Talos shutdown.
  # These were set on the live VMs by hand — keep them here so tofu doesn't strip them
  # and a rebuilt cluster gets the same ordering.
  startup {
    order      = each.value.machine_type == "controlplane" ? 1 : 2
    up_delay   = each.value.machine_type == "controlplane" ? 90 : 15
    down_delay = 120
  }

  lifecycle {
    ignore_changes = [
      # These attributes do not round-trip on `tofu import` (bpg populates them
      # only at create time or as computed defaults), so after importing an
      # existing VM they would otherwise show spurious drift.
      #
      # `disk` is ignored WHOLESALE on purpose: (1) disk[0].file_id is a
      # creation-time image ref that would force destroy/recreate of a running
      # node, and (2) the Proxmox CSI driver attaches extra disks (vm-*-pvc-*)
      # to worker VMs at runtime for PersistentVolumeClaims — tofu must NEVER
      # detach those (doing so destroys PVC data). The OS disk is set at create
      # and resized out-of-band; we do not reconcile it here.
      disk,
      initialization,
      vga,
      hotplug,
      cpu[0].units,
      cpu[0].flags,
      network_device[0].trunks,
      network_device[0].disconnected,
    ]
  }
}
