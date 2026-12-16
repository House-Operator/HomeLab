variable "talos_nodes" {
  description = "Map of Talos node definitions. Add/remove a worker by editing this map."
  type = map(object({
    host_node    = string # Proxmox node name (e.g. "hp")
    machine_type = string # "controlplane" | "worker"
    gpu          = optional(bool, false)
    # Proxmox USB resource-mapping names to pass through (usb0, usb1, …), e.g. ["coral-usb"].
    usb_mappings = optional(list(string), [])
    # Extra Kubernetes node labels (KubeNodeConfig), e.g. which node owns a USB accelerator.
    node_labels = optional(map(string), {})
    ip          = string
    mac_address = string
    vm_id       = number
    cpu         = number
    ram         = number # MiB
    # Balloon minimum (MiB): Proxmox may take guest memory back down to this when the host passes 80% (pvestatd auto-ballooning). The guest
    # drops its file cache first, so the host stops holding RAM the guest is not using. 0 = ballooning off (the VM keeps all `ram`).
    # Not allowed with `gpu`: PCIe passthrough pins every page of the guest.
    # Size it from the pod REQUESTS the node must hold (kubectl describe node: "Allocated resources") plus ~1.5 GiB for the system, not from
    # what the processes use: the guest's MemTotal shrinks to the floor when the host is over 80%, the kubelet's allocatable follows, and
    # pods that no longer fit stay Pending (2026-12-17: floors of 8 and 6 GiB under 9.4 and 4.3 GiB of requests stopped a restart).
    ram_floating = optional(number, 0)
    disk         = number # GiB
  }))
  validation {
    condition     = alltrue([for n in values(var.talos_nodes) : n.ram_floating == 0 || (!n.gpu && n.ram_floating <= n.ram)])
    error_message = "ram_floating must be 0 (off) or at most `ram`, and cannot be used on a node with a GPU (passthrough pins all of its memory)."
  }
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
    # OIDC for kube-apiserver (Talos 1.14 KubeAuthenticationConfig). Optional:
    # on a fresh build these are empty and OIDC is added post-bootstrap once the
    # in-cluster CA exists (scripts/apply-apiserver-oidc.sh). For an existing
    # cluster, set oidc_* so the generated control-plane config matches reality.
    oidc_issuer    = optional(string, "")
    oidc_client_id = optional(string, "")
  })
}

variable "oidc_ca_pem" {
  description = "PEM of the CA that signs the OIDC issuer's TLS cert (internal-ca). Empty on fresh builds (OIDC applied post-bootstrap). Sourced via file() in the root module."
  type        = string
  default     = ""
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
