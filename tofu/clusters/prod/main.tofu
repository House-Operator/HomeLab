module "talos" {
  source = "../../modules/talos-cluster"

  talos_nodes       = var.talos_nodes
  cluster           = var.cluster
  proxmox           = var.proxmox
  proxmox_api_token = var.proxmox_api_token

  # authentik (OIDC issuer) is public via Cloudflare with a publicly-valid cert, so
  # the apiserver trusts it via system roots — no CA pem needed.
  oidc_ca_pem = ""
}

# kubeconfig and talosconfig used to be written next to this file as local_sensitive_file
# resources. Anything that runs from a clean checkout (CI, the bootstrap tool's private copy)
# never has those files, so every plan said "2 to add" and every run looked like it had changes
# to apply, while leaving credentials on the runner. They are read from the outputs instead:
#   tofu output -raw kubeconfig   /   tofu output -raw talosconfig
# `removed` makes tofu forget the two resources without touching any file an operator still has.
removed {
  from = local_sensitive_file.kubeconfig

  lifecycle {
    destroy = false
  }
}

removed {
  from = local_sensitive_file.talosconfig

  lifecycle {
    destroy = false
  }
}

output "cluster_endpoint" {
  value     = module.talos.cluster_endpoint
  sensitive = true
}

output "controlplane_ips" {
  value     = module.talos.controlplane_ips
  sensitive = true
}

output "node_ips" {
  value     = module.talos.node_ips
  sensitive = true
}

# Consumed by the bootstrap workflow (tofu output -raw) so it can talk to the
# cluster without the files on disk. Both contain credentials -> sensitive.
output "kubeconfig" {
  value     = module.talos.kubeconfig
  sensitive = true
}

output "talosconfig" {
  value     = module.talos.talos_client_configuration
  sensitive = true
}
