variable "talos_nodes" {
  description = "Map of Talos node definitions. Add/remove a worker by editing this map."
  type = map(object({
    host_node    = string # Proxmox node name (e.g. "hp")
    machine_type = string # "controlplane" | "worker"
    gpu          = optional(bool, false)
    ip           = string
    mac_address  = string
    vm_id        = number
    cpu          = number
    ram          = number # MiB
    disk         = number # GiB
  }))
}

variable "cluster" {
  description = "Cluster-wide configuration."
  type = object({
    name               = string
    vip                = string
    endpoint           = optional(string)
    vlan_id            = number
    gateway            = string
    subnet_mask        = optional(string, "24")
    dns_servers        = list(string)
    talos_version      = string
    kubernetes_version = string
    cilium_version     = optional(string) # installed in the bootstrap phase, not by this module
    pod_cidr           = string
    service_cidr       = string
  })
}

variable "proxmox" {
  description = "Proxmox connection + placement targets."
  type = object({
    name               = string
    endpoint           = string
    insecure           = optional(bool, false)
    node_name          = string
    datastore_id       = string # VM disks (e.g. local-zfs)
    image_datastore_id = string # Talos images (e.g. local)
    bridge             = string # e.g. vmbr0
    gpu_mapping        = string # Proxmox PCI resource-mapping name for the GPU
  })
}

variable "proxmox_api_token" {
  description = "Proxmox API token in '<user>@<realm>!<tokenid>=<secret>' form. Supplied via TF_VAR_proxmox_api_token."
  type        = string
  sensitive   = true
}
