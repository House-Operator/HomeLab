locals {
  controlplane_nodes = { for k, v in var.talos_nodes : k => v if v.machine_type == "controlplane" }

  first_cp_key = sort(keys(local.controlplane_nodes))[0]
  first_cp_ip  = local.controlplane_nodes[local.first_cp_key].ip

  cluster_endpoint = "https://${var.cluster.vip}:6443"

  node_ips         = [for k, v in var.talos_nodes : v.ip]
  controlplane_ips = [for k, v in local.controlplane_nodes : v.ip]

  # Topology region for the Proxmox CSI driver. MUST match the `region:` field in
  # the CSI config.yaml sealed secret (k8s/infra/storage/proxmox-csi). The zone is
  # per-node: the Proxmox host that runs the VM (each node's host_node).
  csi_region = "homelab"
}

resource "talos_machine_secrets" "this" {
  talos_version = var.cluster.talos_version
}

data "talos_client_configuration" "this" {
  cluster_name         = var.cluster.name
  client_configuration = talos_machine_secrets.this.client_configuration
  endpoints            = local.controlplane_ips
  nodes                = local.node_ips
}

data "talos_machine_configuration" "this" {
  for_each = var.talos_nodes

  cluster_name     = var.cluster.name
  cluster_endpoint = local.cluster_endpoint
  machine_type     = each.value.machine_type
  machine_secrets  = talos_machine_secrets.this.machine_secrets

  talos_version      = var.cluster.talos_version
  kubernetes_version = var.cluster.kubernetes_version

  config_patches = concat(
    [
      templatefile("${path.module}/machine-config/common.yaml.tftpl", {
        region      = local.csi_region
        zone        = each.value.host_node
        nameservers = var.cluster.dns_servers
      }),
      templatefile("${path.module}/machine-config/hostname.yaml.tftpl", {
        hostname = each.key
      }),
      # Pin the installer to the Image Factory image of THIS node's schematic at the
      # cluster's talos_version. The generated default points at the vanilla
      # schematic, so an upgrade would silently drop the system extensions
      # (qemu-guest-agent, NVIDIA driver). Talos 1.14 holds this in the
      # UnattendedInstallConfig document (machine.install is incompatible with it).
      # Derived from talos_version, so it moves with the single Renovate "talos" PR
      # (talosctl + talos_version).
      #
      # The document also REQUIRES provisioning.diskSelector.match (Talos rejects the config
      # otherwise: "provisioning.diskSelector.match is required"). It must select the OS
      # disk only: Proxmox's scsi0, whose stable by-id link ends in drive-scsi0. Not
      # `transport` (the guest reports virtio, not scsi), not /dev/sdX (order-dependent),
      # not size (the OS disk is resized out-of-band); the Proxmox CSI driver hot-plugs the
      # PVC disks as further drives (drive-scsi1, ...). `wipe = false` so a (re)install can never wipe a
      # node that already holds etcd / ephemeral / PVC state (the Talos default is to wipe).
      yamlencode({
        apiVersion = "v1alpha1"
        kind       = "UnattendedInstallConfig"
        installer = {
          # An image reference has no URL scheme (factory_url is the https:// base for the HTTP API).
          image = "${trimprefix(local.factory_url, "https://")}/metal-installer/${local.schematic_id[each.value.gpu ? "nvidia" : "base"]}:${var.cluster.talos_version}"
        }
        provisioning = {
          diskSelector = {
            match = "'/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi0' in disk.symlinks"
          }
          wipe = false
        }
      }),
    ],
    each.value.gpu ? [
      templatefile("${path.module}/machine-config/nvidia.yaml.tftpl", {})
    ] : [],
    # The balloon driver ships with the Talos kernel as a module but nothing loads it. Loaded on every non-GPU node whether or not it has a
    # floor right now: taking it away again (a floor set to 0) changes the machine config and a kernel-module change makes Talos reboot the
    # node, so switching a floor on or off must never touch the Talos config. An idle module costs nothing.
    !each.value.gpu ? [
      templatefile("${path.module}/machine-config/balloon.yaml.tftpl", {})
    ] : [],
    # Extra node labels from the node map (merged with the topology/GPU labels above).
    length(each.value.node_labels) > 0 ? [
      yamlencode({
        apiVersion = "v1alpha1"
        kind       = "KubeNodeConfig"
        labels     = each.value.node_labels
      })
    ] : [],
    [
      each.value.machine_type == "controlplane"
      ? templatefile("${path.module}/machine-config/control-plane.yaml.tftpl", {
        mac_address    = each.value.mac_address
        ip             = each.value.ip
        subnet_mask    = var.cluster.subnet_mask
        gateway        = var.cluster.gateway
        vip            = var.cluster.vip
        pod_cidr       = var.cluster.pod_cidr
        service_cidr   = var.cluster.service_cidr
        oidc_issuer    = var.cluster.oidc_issuer
        oidc_client_id = var.cluster.oidc_client_id
        oidc_ca_pem    = var.oidc_ca_pem
      })
      : templatefile("${path.module}/machine-config/worker.yaml.tftpl", {
        mac_address = each.value.mac_address
        ip          = each.value.ip
        subnet_mask = var.cluster.subnet_mask
        gateway     = var.cluster.gateway
      })
    ],
  )
}

resource "talos_machine_configuration_apply" "this" {
  for_each = var.talos_nodes

  client_configuration        = talos_machine_secrets.this.client_configuration
  machine_configuration_input = data.talos_machine_configuration.this[each.key].machine_configuration
  node                        = each.value.ip
  endpoint                    = each.value.ip

  # "auto": Talos applies live where it can and reboots the node itself where it cannot (a kernel module, install image, ...). Talos 1.14
  # removed the reboot detection that "staged_if_needing_reboot" relied on, so that mode just resolves to "auto" (and warns on every plan).
  # A reboot is NOT drained: before changing something that needs one, temporarily set "staged" so the config waits for a manual, drained
  # `talosctl reboot` per node (see README).
  apply_mode = "auto"

  lifecycle {
    # Re-apply config if the backing VM is recreated. Reference the id, not the resource: the resource reference also fires on every
    # in-place VM update (RAM, balloon, ...), which re-applied the Talos config and regenerated the kubeconfig (and its "no longer
    # marked as sensitive" warning) for a change that has nothing to do with them.
    replace_triggered_by = [proxmox_virtual_environment_vm.this[each.key].id]
  }

  depends_on = [proxmox_virtual_environment_vm.this]
}

resource "talos_machine_bootstrap" "this" {
  client_configuration = talos_machine_secrets.this.client_configuration
  node                 = local.first_cp_ip
  endpoint             = local.first_cp_ip

  depends_on = [talos_machine_configuration_apply.this]
}

data "talos_cluster_health" "this" {
  client_configuration = talos_machine_secrets.this.client_configuration
  endpoints            = local.controlplane_ips
  control_plane_nodes  = local.controlplane_ips
  worker_nodes         = [for k, v in var.talos_nodes : v.ip if v.machine_type == "worker"]

  # Nodes stay NotReady until Cilium is installed in the bootstrap phase; only
  # gate on Talos/etcd health here, not Kubernetes node readiness.
  skip_kubernetes_checks = true

  # Deferred until after all machine configs are applied so the health check
  # uses IPs that actually exist on the network.
  depends_on = [talos_machine_bootstrap.this, talos_machine_configuration_apply.this]

  timeouts = {
    read = "20m"
  }
}

resource "talos_cluster_kubeconfig" "this" {
  client_configuration = talos_machine_secrets.this.client_configuration
  node                 = local.first_cp_ip
  endpoint             = local.first_cp_ip

  depends_on = [talos_machine_bootstrap.this]

  # Regenerate when the control-plane machine config changes (e.g. VIP update),
  # so the kubeconfig server URL stays in sync with the cluster endpoint.
  lifecycle {
    replace_triggered_by = [talos_machine_configuration_apply.this]
  }
}
