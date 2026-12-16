# Node map / cluster / proxmox objects are supplied by the *.auto.tfvars in this
# directory. Types mirror the talos-cluster module exactly.

variable "talos_nodes" {
  type = map(object({
    host_node    = string
    machine_type = string
    gpu          = optional(bool, false)
    usb_mappings = optional(list(string), [])
    # Extra Kubernetes node labels (KubeNodeConfig), e.g. which node owns a USB accelerator.
    node_labels = optional(map(string), {})
    ip          = string
    mac_address = string
    vm_id       = number
    cpu         = number
    ram         = number
    # Balloon minimum in MiB (0 = off); see the module's variable of the same name.
    ram_floating = optional(number, 0)
    disk         = number
  }))
}

variable "cluster" {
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
    cilium_version     = optional(string)
    pod_cidr           = string
    service_cidr       = string
    oidc_issuer        = optional(string, "")
    oidc_client_id     = optional(string, "")
  })
}

variable "proxmox" {
  type = object({
    name               = string
    endpoint           = string
    insecure           = optional(bool, false)
    node_name          = string
    datastore_id       = string
    image_datastore_id = string
    bridge             = string
    gpu_mapping        = string
  })
}

variable "proxmox_api_token" {
  description = "Proxmox API token '<user>@<realm>!<id>=<secret>'. Set via TF_VAR_proxmox_api_token."
  type        = string
  sensitive   = true
}

variable "proxmox_ssh_username" {
  description = "SSH user on the Proxmox node (bpg provider needs SSH for some disk-import ops). Uses the local SSH agent for auth."
  type        = string
  default     = "root"
}

variable "tf_state_passphrase" {
  description = "Passphrase (>=16 chars) used to encrypt local OpenTofu state. Set via TF_VAR_tf_state_passphrase; never commit it."
  type        = string
  sensitive   = true
}
