terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = ">= 0.100.0"
    }
    talos = {
      source  = "siderolabs/talos"
      version = ">= 0.10.0, < 0.13.0" # avoid the 0.13 alpha
    }
    http = {
      source  = "hashicorp/http"
      version = ">= 3.4.5"
    }
  }
}
