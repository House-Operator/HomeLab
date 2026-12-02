terraform {
  required_version = ">= 1.9.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = ">= 0.100.0"
    }
    talos = {
      source  = "siderolabs/talos"
      version = ">= 0.10.0, < 0.13.0"
    }
    http = {
      source  = "hashicorp/http"
      version = ">= 3.4.5"
    }
    local = {
      source  = "hashicorp/local"
      version = ">= 2.4.0"
    }
  }
}

provider "proxmox" {
  endpoint  = var.proxmox.endpoint
  insecure  = var.proxmox.insecure
  api_token = var.proxmox_api_token

  # bpg needs SSH to the PVE node for a few disk operations (image import).
  # Auth via the local SSH agent / CI agent — no password in config.
  ssh {
    agent    = true
    username = var.proxmox_ssh_username
  }
}

provider "talos" {}

provider "http" {}
