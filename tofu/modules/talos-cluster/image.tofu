locals {
  factory_url = "https://factory.talos.dev"

  # Base schematic: qemu-guest-agent only (control-plane + general workers).
  base_schematic = yamlencode({
    customization = {
      systemExtensions = {
        officialExtensions = [
          "siderolabs/qemu-guest-agent",
        ]
      }
    }
  })

  # NVIDIA schematic: production driver + container toolkit for the GPU worker.
  nvidia_schematic = yamlencode({
    customization = {
      systemExtensions = {
        officialExtensions = [
          "siderolabs/qemu-guest-agent",
          "siderolabs/nonfree-kmod-nvidia-production",
          "siderolabs/nvidia-container-toolkit-production",
        ]
      }
    }
  })

  # One download per (Proxmox node, variant) actually used by the node map.
  image_downloads = {
    for k, v in var.talos_nodes :
    "${v.host_node}_${v.gpu ? "nvidia" : "base"}" => {
      host_node = v.host_node
      variant   = v.gpu ? "nvidia" : "base"
    }...
  }
}

# Register the schematics with the Talos Image Factory and read back their ids.
# POST avoids the provider's known schematic-drift issue; the id is deterministic
# for a given schematic body, so this is idempotent.
data "http" "base_schematic_id" {
  url          = "${local.factory_url}/schematics"
  method       = "POST"
  request_body = local.base_schematic
}

data "http" "nvidia_schematic_id" {
  url          = "${local.factory_url}/schematics"
  method       = "POST"
  request_body = local.nvidia_schematic
}

locals {
  schematic_id = {
    base   = jsondecode(data.http.base_schematic_id.response_body)["id"]
    nvidia = jsondecode(data.http.nvidia_schematic_id.response_body)["id"]
  }
}

# bpg/proxmox renamed this resource type (the old name is removed in provider v1.0). The state is
# moved to the new type by the provider; the arguments are identical.
moved {
  from = proxmox_virtual_environment_download_file.talos
  to   = proxmox_download_file.talos
}

resource "proxmox_download_file" "talos" {
  for_each = local.image_downloads

  node_name    = each.value[0].host_node
  content_type = "iso"
  datastore_id = var.proxmox.image_datastore_id

  file_name               = "talos-${var.cluster.talos_version}-${each.value[0].variant}-nocloud-amd64.img"
  url                     = "${local.factory_url}/image/${local.schematic_id[each.value[0].variant]}/${var.cluster.talos_version}/nocloud-amd64.raw.gz"
  decompression_algorithm = "gz"
  overwrite               = false

  lifecycle {
    # url + decompression_algorithm are download-time attributes that bpg cannot
    # read back, so they do not round-trip on import and would otherwise force a
    # destroy/recreate (re-download) of an already-present image. They are still
    # used at create time on a fresh build.
    ignore_changes = [url, decompression_algorithm, overwrite]
  }
}
